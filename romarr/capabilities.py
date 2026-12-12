"""Everything ROMarr can do, in one directory.

ROMarr's abilities live in three places: features built into the app, plugins
that ship inside ROMarr but stay off until turned on (``builtin_plugins``),
and ROM Hub plugins from the official catalogue or from catalogues an
operator added. Somebody looking for "can it put games on my handheld?" should
not have to know which of the three answers. This module merges them into one
list of *capabilities*, each grouped by what it does, with:

* where it works (Windows, macOS, Linux, Docker, the Android app);
* which game systems it covers, for plugins that say;
* whether it is ready here, needs setting up, is off or is not installed;
* the one action that gets it going (open, set up, turn on, install, enable,
  repair).

New ROM Hub plugins appear without a ROMarr release. The installed catalogue
is read on every request, and the live official catalogue on GitHub (cached
for six hours) adds any plugin published since the installed ROM Hub was
built. Installing one of those registers the live catalogue as a ROM Hub
source first, so the install goes through ROM Hub's own checks: a fetched
catalogue cannot widen any plugin's permissions, and it cannot replace a
plugin the bundled catalogue already lists.

A capability a plugin declares that this module has never heard of still
shows, in the "More" group under its own name, so nothing a plugin author
adds is hidden.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import builtin_plugins

#: Group id -> (label, one line saying what is in it). Ordered the way a
#: person sets ROMarr up: find, fetch, file, describe, play, then the rest.
GROUPS: dict[str, tuple[str, str]] = {
    "find": ("Find games", "Search sources, wanted lists, discovery and catalogues."),
    "download": ("Download", "Download clients, debrid, Usenet and direct downloads."),
    "organise": ("Organise & verify", "Libraries, imports, DAT checks, sets, renaming and conversion."),
    "metadata": ("Metadata & artwork", "Names, covers, artwork, soundtracks and game details."),
    "play": ("Play", "Emulators, cores, BIOS, players and streaming."),
    "devices": ("Devices & sync", "Handhelds, consoles, launchers and your other ROMarrs."),
    "share": ("Friends & sharing", "Friends' libraries, netplay, Discord and stats."),
    "automate": ("Automate & connect", "Notifications, APIs, AI agents and scheduled work."),
    "look": ("Look & feel", "Themes, languages and the way the app works."),
    "maintain": ("Keep it healthy", "Health checks, updates, security and backups."),
    "more": ("More", "Capabilities plugins declare that do not fit the groups above."),
}

#: A plugin capability -> the group it belongs to. The first capability a
#: plugin lists that is here decides its main group; every one counts for
#: filtering. Unknown capabilities go to "more".
PLUGIN_CAPABILITY_GROUPS: dict[str, str] = {
    "search": "find",
    "sync": "find",
    "importer": "download",
    "torrent": "download",
    "metadata": "metadata",
    "cores": "play",
    "assets": "play",
    "firmware": "play",
    "stream": "play",
    "census": "organise",
}

#: Plain words for each plugin capability, shown on the card.
CAPABILITY_LABELS: dict[str, str] = {
    "search": "Finds games",
    "sync": "Refreshes its sources",
    "importer": "Downloads",
    "torrent": "Sends torrents to your client",
    "metadata": "Adds game details",
    "cores": "Emulator cores and tools",
    "assets": "Cheats, overlays and controller profiles",
    "firmware": "BIOS and firmware",
    "stream": "Plays or opens in the browser",
    "census": "Counts what a source holds",
}

#: The places ROMarr runs, in the order the page shows them.
OS_KEYS = ("windows", "macos", "linux", "docker", "android")
OS_LABELS = {"windows": "Windows", "macos": "macOS", "linux": "Linux",
             "docker": "Docker", "android": "Android"}
#: How well a capability works on one of them. "server" means the Android
#: app shows it and a ROMarr server it is connected to does the work.
SUPPORT = ("yes", "limited", "server", "no")

KINDS = {
    "feature": "Built in",
    "builtin": "Built-in plugin",
    "official": "Official plugin",
    "community": "Community plugin",
    "local": "Installed by hand",
}

STATUS_LABELS = {
    "ready": "Ready",
    "needs_setup": "Needs setup",
    "off": "Off",
    "not_installed": "Not installed",
    "disabled": "Installed, turned off",
    "on": "On",
    "broken": "Needs repair",
    "server_only": "Runs on your ROMarr server",
}

#: ROM Hub source name ROMarr gives the live official catalogue.
LIVE_SOURCE_NAME = "official-live"
#: After a failed read of the live catalogue, wait this long before trying
#: again, so an offline install does not pay a timeout on every page view.
LIVE_RETRY_SECONDS = 600

DATA_FILE = Path(__file__).with_name("capabilities_builtin.json")

_live_lock = threading.Lock()
_live_state: dict = {"failed_at": 0.0}


# -- built-in features -------------------------------------------------------

@lru_cache(maxsize=1)
def builtin_features() -> tuple[dict, ...]:
    """The built-in feature list, read once from ``capabilities_builtin.json``."""
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    rows = data.get("features") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"{DATA_FILE.name}: expected a 'features' list")
    return tuple(rows)


def _truthy(value) -> bool:
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().lower() not in ("0", "false", "no", "off")
    return bool(value)


def check_setup(check: dict, ctx: "Context") -> bool:
    """Whether one setup check passes. An empty check always passes.

    Checks are data, not code, so the JSON file can say what "set up" means
    for a feature without importing anything:

    * ``{"list": "indexers"}`` -- the store list has a row (optionally whose
      ``field`` equals ``equals``);
    * ``{"setting": "dat_path", "path": [...]}`` -- the setting, or a key
      inside it, is set;
    * ``{"env": "ROMM_URL"}`` -- the environment variable is set;
    * ``{"builtin": "handheld-sync"}`` -- that built-in plugin is on;
    * ``{"hub": true}`` / ``{"hub_search": true}`` -- ROM Hub runs here, or
      has a searchable plugin;
    * ``{"any": [...]}`` -- at least one of the checks passes.
    """
    if not check:
        return True
    if "any" in check:
        return any(check_setup(c, ctx) for c in check["any"] or [])
    if "list" in check:
        rows = ctx.list_items(check["list"])
        field = check.get("field")
        if field:
            wanted = str(check.get("equals") or "").lower()
            return any(str(r.get(field) or "").lower() == wanted for r in rows)
        return bool(rows)
    if "setting" in check:
        value = ctx.settings.get(check["setting"])
        for key in check.get("path") or []:
            value = value.get(key) if isinstance(value, dict) else None
        return _truthy(value)
    if "env" in check:
        return _truthy(ctx.env.get(check["env"]))
    if "builtin" in check:
        return builtin_plugins.enabled(ctx.settings, check["builtin"])
    if check.get("hub"):
        return ctx.hub_runtime
    if check.get("hub_search"):
        return ctx.hub_search
    return False


def _feature_item(row: dict, ctx: "Context") -> dict:
    ready = check_setup(row.get("setup") or {}, ctx)
    status = "ready" if ready else "needs_setup"
    page = str(row.get("page") or "")
    return {
        "id": "feature:" + row["id"],
        "kind": "feature",
        "name": row["name"],
        "summary": row["summary"],
        "group": row["group"],
        "groups": [row["group"]],
        "keywords": list(row.get("keywords") or []),
        "capabilities": [],
        "platforms": [],
        "page": page,
        "docs": row.get("docs") or "",
        "os": dict(row.get("os") or {}),
        "os_note": row.get("os_note") or "",
        "android_note": row.get("android_note") or "",
        "status": status,
        "action": {"kind": "open", "page": page,
                   "label": "Open" if ready else "Set up"},
    }


# -- built-in plugins --------------------------------------------------------

#: Where each built-in plugin works, when it differs from everywhere.
_BUILTIN_OS = {
    "handheld-sync": {"android": "limited"},
}
_BUILTIN_GROUP = {"handheld-sync": "devices"}


def _builtin_item(row: dict) -> dict:
    slug = row["slug"]
    on = bool(row.get("enabled"))
    os_support = {k: "yes" for k in OS_KEYS}
    os_support.update(_BUILTIN_OS.get(slug, {}))
    group = _BUILTIN_GROUP.get(slug, "more")
    return {
        "id": "builtin:" + slug,
        "kind": "builtin",
        "name": row["name"],
        "summary": row["summary"],
        "group": group,
        "groups": [group],
        "keywords": [slug.replace("-", " "), "built-in plugin"],
        "capabilities": [],
        "platforms": [],
        "page": row.get("page") or "",
        "docs": "",
        "credit": row.get("credit") or "",
        "repository": row.get("upstream_url") or "",
        "os": os_support,
        "os_note": "",
        "android_note": "",
        "status": "on" if on else "off",
        "action": ({"kind": "open", "page": row.get("page") or "", "label": "Open"} if on
                   else {"kind": "activate", "label": "Turn on"}),
    }


# -- ROM Hub plugins ---------------------------------------------------------

def plugin_groups(capabilities) -> list[str]:
    """Every group a plugin's capabilities fall in, main group first."""
    out = []
    for cap in capabilities or []:
        group = PLUGIN_CAPABILITY_GROUPS.get(str(cap).lower(), "more")
        if group not in out:
            out.append(group)
    return out or ["more"]


def plugin_os(entry: dict) -> dict:
    """Where a ROM Hub plugin works.

    ROM Hub runs plugins on Windows, macOS, Linux and in Docker (its CI loads
    every catalogue plugin on the first three). The Android app lists them and
    leaves running them to a ROMarr server. A catalogue entry may narrow this
    with ``os`` (a list of the keys in ``OS_KEYS``); anything it leaves out
    is then "no", except Android, which can still reach a server.
    """
    support = {"windows": "yes", "macos": "yes", "linux": "yes", "docker": "yes",
               "android": "server"}
    listed = entry.get("os")
    if isinstance(listed, (list, tuple)) and listed:
        named = {str(x).lower() for x in listed}
        for key in OS_KEYS:
            if key == "android":
                support[key] = "yes" if key in named else "server"
            else:
                support[key] = "yes" if key in named else "no"
    return support


def _plugin_kind(entry: dict) -> str:
    origin = entry.get("origin")
    if origin == "official":
        return "official"
    if origin == "catalogue":
        return "community"
    return "local"


def _plugin_item(entry: dict, *, runtime: bool, live_only: bool = False, here: str = '') -> dict:
    slug = entry["slug"]
    caps = [str(c) for c in entry.get("capabilities") or []]
    groups = plugin_groups(caps)
    installed = bool(entry.get("installed"))
    enabled = bool(entry.get("enabled"))
    if not runtime or entry.get("runnable") is False:
        status = "server_only"
        action = {"kind": "none", "label": "Runs on your ROMarr server"}
    elif entry.get("broken"):
        status = "broken"
        action = {"kind": "activate", "label": "Repair"}
    elif not installed:
        status = "not_installed"
        action = {"kind": "activate",
                  "label": "Install · key needed" if entry.get("key_required") else "Install"}
    elif not enabled:
        status = "disabled"
        action = {"kind": "activate", "label": "Turn on"}
    else:
        status = "on"
        action = {"kind": "configure", "slug": slug, "label": "Set up"}
    support = plugin_os(entry)
    declared = entry.get("os")
    native_android = (here == "android" and runtime and entry.get("runnable") is not False
                      and (not declared or support["android"] == "yes"))
    if native_android:
        support["android"] = "yes"
    android_note = ("The Android app on this device can host supported plugins."
                    if native_android else "This plugin can be used through a ROMarr server on Android.")
    keywords = [slug.replace("-", " "), *(CAPABILITY_LABELS.get(c, c).lower() for c in caps)]
    return {
        "id": "plugin:" + slug,
        "slug": slug,
        "kind": _plugin_kind(entry),
        "name": entry.get("name") or slug,
        "summary": entry.get("description") or "",
        "group": groups[0],
        "groups": groups,
        "keywords": keywords,
        "capabilities": caps,
        "capability_labels": [CAPABILITY_LABELS.get(c.lower(), c) for c in caps],
        "platforms": [str(p) for p in entry.get("platforms") or []],
        "page": "hub",
        "docs": "PLUGINS.md",
        "author": entry.get("author") or "",
        "version": entry.get("version") or "",
        "repository": entry.get("repository") or "",
        "catalogue": entry.get("catalogue") or "",
        "key_required": bool(entry.get("key_required")),
        "network": list(entry.get("network") or [])[:6],
        "new": live_only,
        "os": support,
        "os_note": "",
        "android_note": android_note,
        "status": status,
        "action": action,
    }


def live_official(fetch=None) -> list[dict]:
    """The live official catalogue's entries, or [] when it cannot be read.

    A failed read is remembered for ``LIVE_RETRY_SECONDS`` so an offline
    install answers at once instead of waiting on a timeout every time.
    """
    from . import hub

    with _live_lock:
        if time.time() - _live_state["failed_at"] < LIVE_RETRY_SECONDS:
            return []
    result = hub.official_catalogue(fetch)
    if result.get("error"):
        with _live_lock:
            _live_state["failed_at"] = time.time()
        return []
    return list(result.get("items") or [])


def plugin_entries(*, catalogue: dict, live: list[dict] | None, here: str = '') -> list[dict]:
    """Directory items for every plugin ROM Hub lists, plus newly published ones."""
    runtime = bool(catalogue.get("runtime", True))
    rows = [r for r in catalogue.get("items") or [] if isinstance(r, dict) and r.get("slug")]
    items = [_plugin_item(r, runtime=runtime, here=here) for r in rows]
    if runtime and live:
        known = {r["slug"] for r in rows}
        for row in live:
            if row.get("slug") and row["slug"] not in known:
                entry = dict(row, origin="official", installed=False, enabled=False,
                             runnable=True)
                items.append(_plugin_item(entry, runtime=True, live_only=True))
    return items


# -- the directory -----------------------------------------------------------

class Context:
    """What the directory reads about this install. Built from the service in
    ``app``; tests build one directly."""

    def __init__(self, *, settings: dict, list_items, env=None, hub_runtime=False,
                 hub_search=False, here: str = ""):
        self.settings = settings or {}
        self.list_items = list_items
        self.env = os.environ if env is None else env
        self.hub_runtime = bool(hub_runtime)
        self.hub_search = bool(hub_search)
        self.here = here or this_install(self.env)


def this_install(env=None) -> str:
    """Which of ``OS_KEYS`` this ROMarr is running on."""
    env = os.environ if env is None else env
    if env.get("ROMARR_ANDROID") == "1" or sys.platform == "android":
        return "android"
    if env.get("ROMARR_DOCKER") == "1" or Path("/.dockerenv").exists():
        return "docker"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def build(ctx: Context, *, catalogue: dict | None = None, live: list[dict] | None = None) -> list[dict]:
    """Every capability: built-in features, built-in plugins, then ROM Hub plugins."""
    items = [_feature_item(row, ctx) for row in builtin_features()]
    items += [_builtin_item(row) for row in builtin_plugins.catalogue(ctx.settings)]
    items += plugin_entries(catalogue=catalogue or {"items": [], "runtime": ctx.hub_runtime},
                            live=live, here=ctx.here)
    for item in items:
        support = item["os"].get(ctx.here, "yes")
        item["works_here"] = support in ("yes", "limited") or (
            support == "server" and ctx.here == "android")
        item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
        item["kind_label"] = KINDS.get(item["kind"], item["kind"])
        item["group_label"] = GROUPS.get(item["group"], GROUPS["more"])[0]
    return items


def _haystack(item: dict) -> str:
    return " ".join([
        item.get("name") or "", item.get("summary") or "", item.get("author") or "",
        " ".join(item.get("keywords") or []), " ".join(item.get("capabilities") or []),
        " ".join(item.get("capability_labels") or []), item.get("group_label") or "",
        item.get("slug") or "",
    ]).lower()


def search(items: list[dict], query: str = "", *, group: str = "", kind: str = "",
           os_key: str = "", platform: str = "", status: str = "") -> list[dict]:
    """Filter and rank the directory.

    Every word of the query must appear somewhere in the item; a match in the
    name ranks above one in the keywords, which ranks above the summary.
    ``status`` takes a status id, or ``ready`` (works now), ``todo`` (needs
    something from you) and ``here`` (works on this install).
    """
    words = [w for w in str(query or "").lower().split() if w]
    group = str(group or "").lower()
    kind = str(kind or "").lower()
    os_key = str(os_key or "").lower()
    platform = str(platform or "").lower()
    status = str(status or "").lower()
    scored = []
    for item in items:
        if group and group not in item.get("groups", [item.get("group")]):
            continue
        if kind:
            wanted = {"plugin": {"official", "community", "local", "builtin"},
                      "unofficial": {"community", "local"}}.get(kind, {kind})
            if item["kind"] not in wanted:
                continue
        if os_key and item["os"].get(os_key, "no") == "no":
            continue
        if platform and platform not in [p.lower() for p in item.get("platforms") or []]:
            continue
        if status:
            if status == "here":
                if not item.get("works_here"):
                    continue
            elif status == "ready":
                if item["status"] not in ("ready", "on"):
                    continue
            elif status == "todo":
                if item["status"] not in ("needs_setup", "off", "disabled", "broken",
                                          "not_installed"):
                    continue
            elif item["status"] != status:
                continue
        if not words:
            scored.append((0, item))
            continue
        hay = _haystack(item)
        if not all(w in hay for w in words):
            continue
        name = (item.get("name") or "").lower()
        keys = " ".join(item.get("keywords") or []).lower()
        if " ".join(words) == name:
            rank = 0
        elif all(w in name for w in words):
            rank = 1
        elif all(w in keys or w in name for w in words):
            rank = 2
        else:
            rank = 3
        scored.append((rank, item))
    order = list(GROUPS)
    scored.sort(key=lambda pair: (pair[0], order.index(pair[1]["group"])
                                  if pair[1]["group"] in order else len(order),
                                  pair[1]["kind"] != "feature", (pair[1]["name"] or "").lower()))
    return [item for _, item in scored]


def facets(items: list[dict]) -> dict:
    """Counts for the filter menus, from what is actually listed."""
    groups: dict[str, int] = {}
    kinds: dict[str, int] = {}
    platforms: dict[str, int] = {}
    statuses: dict[str, int] = {}
    os_counts = {k: 0 for k in OS_KEYS}
    for item in items:
        for g in item.get("groups") or [item["group"]]:
            groups[g] = groups.get(g, 0) + 1
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
        statuses[item["status"]] = statuses.get(item["status"], 0) + 1
        for p in item.get("platforms") or []:
            platforms[p] = platforms.get(p, 0) + 1
        for k in OS_KEYS:
            if item["os"].get(k, "no") != "no":
                os_counts[k] += 1
    order = list(GROUPS)
    return {
        "groups": [{"id": g, "label": GROUPS[g][0], "blurb": GROUPS[g][1], "count": groups[g]}
                   for g in order if g in groups],
        "kinds": [{"id": k, "label": KINDS[k], "count": kinds[k]} for k in KINDS if k in kinds],
        "os": [{"id": k, "label": OS_LABELS[k], "count": os_counts[k]} for k in OS_KEYS],
        "statuses": [{"id": s, "label": STATUS_LABELS[s], "count": statuses[s]}
                     for s in STATUS_LABELS if s in statuses],
        "platforms": sorted(platforms.items()),
    }


def summary(items: list[dict]) -> dict:
    """Totals for the page header."""
    return {
        "total": len(items),
        "features": sum(1 for i in items if i["kind"] == "feature"),
        "plugins": sum(1 for i in items if i["kind"] != "feature"),
        "official": sum(1 for i in items if i["kind"] in ("official", "builtin")),
        "unofficial": sum(1 for i in items if i["kind"] in ("community", "local")),
        "new": sum(1 for i in items if i.get("new")),
        "ready": sum(1 for i in items if i["status"] in ("ready", "on")),
    }


def find(items: list[dict], ident: str) -> dict | None:
    for item in items:
        if item["id"] == ident:
            return item
    return None


# -- one-step activation -----------------------------------------------------

def activate(item: dict, *, turn_on_builtin, hub_module=None) -> dict:
    """Do the one thing that gets a capability going.

    * a built-in feature: nothing to do here; the answer names the page that
      sets it up;
    * a built-in plugin: turn it on (``turn_on_builtin(slug)``);
    * a ROM Hub plugin: install it (registering the live official catalogue
      first when it is newer than the installed one), turn it on if it is
      off, or repair it.

    The answer always has ``ok`` and, on success, ``next``: ``{"page": ...}``
    to open a page or ``{"configure": slug}`` to open a plugin's settings.
    """
    if hub_module is None:
        from . import hub as hub_module
    kind = item["kind"]
    status = item["status"]
    if kind == "feature":
        return {"ok": True, "id": item["id"], "next": {"page": item["page"]}}
    if kind == "builtin":
        if status == "off":
            turn_on_builtin(item["id"].split(":", 1)[1])
        return {"ok": True, "id": item["id"], "next": {"page": item["page"]}}
    slug = item.get("slug") or item["id"].split(":", 1)[1]
    if status == "server_only":
        return {"ok": False, "id": item["id"],
                "error": "Plugins run on a ROMarr server or desktop install. Install "
                         "it there and open that ROMarr from this device."}
    if status == "on":
        return {"ok": True, "id": item["id"], "next": {"configure": slug}}
    if status == "broken":
        result = hub_module.repair_plugin(slug)
    elif status == "disabled":
        result = hub_module.enable(slug)
    else:
        if item.get("new"):
            followed = hub_module.follow_official_catalogue()
            if not followed.get("ok"):
                return {"ok": False, "id": item["id"], "error": followed.get("error")}
        result = hub_module.install(slug)
        if result.get("ok"):
            # A fresh install can land switched off; one step means usable.
            enabled = hub_module.enable(slug)
            if not enabled.get("ok"):
                result = dict(result, warning="Installed, but it could not be turned on: "
                              + str(enabled.get("err") or enabled.get("error") or ""))
    if not result.get("ok"):
        return {"ok": False, "id": item["id"],
                "error": str(result.get("error") or result.get("err")
                             or "ROM Hub could not finish that. Check the server log.")}
    out = {"ok": True, "id": item["id"], "next": {"configure": slug}}
    if result.get("warning"):
        out["warning"] = result["warning"]
    return out
