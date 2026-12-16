"""One page per installed ROM Hub plugin: what it is, its settings, how to use it, and a way to try it.

Everything here is read from the plugin itself -- its manifest's config schema,
its README, its catalogue entry -- so a plugin nobody wrote a ROMarr card for
still gets a working settings form. The two hand-built cards (Compressatorium,
Mister Download Manager) keep their own validation; this is the generic path.

Secrets are write-only from here on: a `secret`-typed field goes to ROM Hub's
secret store (keyring or encrypted file), never to `state.json`, and the page
only ever learns whether one is set.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

from . import hub

log = logging.getLogger(__name__)

_lock = threading.Lock()
_sync_jobs = OrderedDict()
_MAX_ACTIVE_SYNC_JOBS = 4
_MAX_SAVED_SYNC_JOBS = 48
_SYNC_URL = re.compile(r"https?://[^\s<>]+", re.I)

#: The README is shown in the page; a runaway one is cut rather than shipped whole.
MAX_README_CHARS = 40_000
#: Rows a "try it" search shows.
TRY_LIMIT = 15
#: Shown when a plugin asks GitHub's API for listings.
_GITHUB_HOSTS = ("api.github.com", "raw.githubusercontent.com", "github.com")

#: What each capability does in ROMarr, and where to use it. Plain words,
#: because this is the paragraph an operator reads right after installing.
CAPABILITY_GUIDE = {
    "sync": ("Refreshes the plugin's configured sources", [
        "Save settings to sync automatically, or select Sync now to refresh using the saved settings.",
    ]),
    "search": ("Finds games", [
        "Try a search below to see results from this plugin.",
        "Eligible downloads can appear in Interactive Search and be grabbed from Wanted.",
    ]),
    "importer": ("Downloads what it finds", [
        "Grabbing one of its results downloads through ROM Hub, then ROMarr imports it into your library.",
        "Needs a ROM Hub download client. Use \"Set up ROM Hub downloads\" on the plugins page if you have none.",
    ]),
    "metadata": ("Adds details to games already in RomM", [
        "Enrich a RomM game by its id below. This writes to your RomM library.",
        "A RomM game's id is the number in its URL, for example /rom/61640.",
        "No match? Give the exact name or hash the plugin uses (for a zipped ROM, RomM's "
        "hash is of the zip, not the ROM inside it).",
    ]),
    "cores": ("Lists emulator cores and tools", [
        "List what it offers below. Install one from the server with: rom-hub cores install <plugin> <core>.",
    ]),
    "assets": ("Lists emulator add-ons (cheats, overlays, controller profiles)", [
        "List what it offers below. Install one from the server with: rom-hub assets install <plugin> <asset>.",
    ]),
    "firmware": ("Lists BIOS and firmware files it can provide", [
        "List what it offers below. Install one from the server with: rom-hub firmware install <plugin> <id>.",
    ]),
    "stream": ("Plays or opens items in the browser", [
        "In Try it, select Open in browser when a result offers a browser handoff.",
        "Sign in to the source in the same browser if the source requires it.",
    ]),
}

_BRAND_BLOCK = re.compile(r"<table><tr><td>.*?</td></tr></table>\s*", re.S)
_CONFIG_ROW = re.compile(r"^\|\s*`([A-Za-z0-9_]+)`\s*\|(.*)\|\s*$", re.M)


def _registry():
    _, registry = hub._import()
    return registry.Registry(hub.HOME)


def _catalogue_entry(slug: str) -> dict:
    try:
        for item in hub.plugins().get("items") or []:
            if item.get("slug") == slug:
                return item
    except Exception:  # noqa: BLE001 - the page still works without it
        log.warning("could not read the catalogue entry for %s", slug)
    return {}


def _readme(path: Path) -> str:
    try:
        text = (Path(path) / "README.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    text = _BRAND_BLOCK.sub("", text)
    if len(text) > MAX_README_CHARS:
        text = text[:MAX_README_CHARS] + "\n\n(README shortened; the full text is in the plugin's repository.)"
    return text


def _field_help(readme: str) -> dict:
    """`key -> meaning` from a README config table: | `key` | type | default | meaning |."""
    out = {}
    for key, rest in _CONFIG_ROW.findall(readme or ""):
        cells = [c.strip() for c in rest.split("|")]
        if cells and cells[-1]:
            out[key] = re.sub(r"\*\*|`", "", cells[-1])
    return out


_WHATS_NEW = re.compile(r"^#{2,3}\s+What'?s new in\s+v?(?P<v>\d+\.\d+\.\d+)\b.*$", re.M | re.I)
_NEXT_HEADING = re.compile(r"^#{1,3}\s+\S", re.M)
_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def _plugin_card():
    """ROM Hub's shared plugin card, when the installed ROM Hub has one.

    The same card drives ``rom-hub plugin info``, so the dashboard and the CLI
    say the same thing about a plugin. Older ROM Hub builds lack it, and the
    small readers below stand in for it.
    """
    try:
        from rom_hub import plugin_card
    except Exception:  # noqa: BLE001 - optional, older ROM Hub
        return None
    return plugin_card


def _whats_new(readme: str, version: str) -> dict:
    """The README's "What's new in X" section: ``{"version", "items"}`` or ``{}``."""
    card = _plugin_card()
    if card is not None and hasattr(card, "whats_new"):
        try:
            return card.whats_new(readme, version or None) or card.whats_new(readme)
        except Exception:  # noqa: BLE001 - fall back to the local reader
            log.warning("plugin card could not read What's new")
    text = readme or ""
    matches = list(_WHATS_NEW.finditer(text))
    pick = next((m for m in matches if m.group("v") == version), matches[0] if matches else None)
    if pick is None:
        return {}
    nxt = _NEXT_HEADING.search(text, pick.end())
    body = text[pick.end():nxt.start() if nxt else len(text)].strip()
    items = [re.sub(r"\s+", " ", b).strip() for b in re.findall(r"^[-*]\s+(.+)$", body, re.M)]
    if not items:
        items = [re.sub(r"\s+", " ", p).strip() for p in body.split("\n\n") if p.strip()]
    return {"version": pick.group("v"), "items": items[:12]}


def _update_available(installed: str, listed: str) -> bool:
    """Whether the catalogue lists a newer version than the one installed."""
    card = _plugin_card()
    if card is not None and hasattr(card, "update_available"):
        try:
            return bool(card.update_available(installed, listed))
        except Exception:  # noqa: BLE001 - fall back to the local compare
            pass
    a, b = _SEMVER.match(str(installed or "")), _SEMVER.match(str(listed or ""))
    return bool(a and b and tuple(map(int, b.groups())) > tuple(map(int, a.groups())))


def _secret_store():
    from rom_hub import secrets
    return secrets.open_store(hub.HOME)


def _secret_set(slug: str, key: str, config: dict) -> bool:
    try:
        if _secret_store().get(slug, key):
            return True
    except Exception:  # noqa: BLE001 - an unreadable store reads as "not set"
        log.warning("could not read the secret store for %s", slug)
    return bool(config.get(key))  # an un-migrated plaintext value


def detail(slug: str) -> dict:
    """Everything the dashboard shows for one installed plugin."""
    try:
        plugin = _registry().get(slug)
    except Exception as exc:  # noqa: BLE001 - registry raises its own error types
        return {"ok": False, "error": f"{slug} is not installed: {exc}"}
    manifest = plugin.manifest
    config = dict(getattr(plugin, "config", None) or {})
    schema = dict(getattr(manifest, "config_schema", None) or {})
    readme = _readme(plugin.path)
    help_text = _field_help(readme)
    entry = _catalogue_entry(slug)
    fields = []
    for key, spec in schema.items():
        spec = spec if isinstance(spec, dict) else {}
        kind = str(spec.get("type") or "str")
        field = {"key": key, "type": kind, "default": spec.get("default"),
                 "help": help_text.get(key, ""),
                 "required": spec.get("required") is True or
                 (kind == "secret" and bool(entry.get("key_required")))}
        if kind == "secret":
            field["set"] = _secret_set(slug, key, config)
        else:
            field["value"] = config.get(key, spec.get("default"))
        fields.append(field)
    capabilities = sorted(getattr(manifest, "capabilities", None) or {})
    guide = CAPABILITY_GUIDE
    if slug in hub.BROWSER_ONLY_SEARCH_PLUGINS:
        guide = {**guide, "search": ("Finds games for your browser", [
            "Search the plugin's catalogue under Try it. Your browser handles downloads.",
        ])}
    network = list(getattr(manifest, "network", None) or [])
    needs = [f"Needs your {f['key'].replace('_', ' ').replace('api', 'API')}: add it under "
             f"Settings below. The README says where to get one."
             for f in fields if f["type"] == "secret" and not f["set"] and entry.get("key_required")]
    uses_github = any(h in network for h in _GITHUB_HOSTS)
    if uses_github and not hub.github_token_set():
        needs.append("Reads GitHub's API, which allows 60 requests an hour without a token. "
                     "Add a GitHub token in Settings -> General to lift that.")
    version = str(getattr(manifest, "version", "") or "")
    listed = str(entry.get("version") or "")
    return {
        "ok": True,
        "slug": slug,
        "name": getattr(manifest, "name", "") or slug,
        "version": version,
        "enabled": bool(getattr(plugin, "enabled", True)),
        "description": entry.get("description") or "",
        "repository": entry.get("repository") or "",
        "terms": entry.get("terms") or "",
        "platforms": entry.get("platforms") or [],
        "capabilities": capabilities,
        "network": network,
        "guide": [{"capability": c, "title": guide[c][0], "steps": guide[c][1]}
                  for c in capabilities if c in guide],
        "fields": fields,
        "needs": needs,
        "uses_github": uses_github,
        "readme": readme,
        "whats_new": _whats_new(readme, version),
        "catalogue_version": listed,
        "update_available": _update_available(version, listed),
    }


def _coerce(kind: str, key: str, value):
    if kind == "int":
        try:
            return int(str(value).strip())
        except ValueError:
            raise ValueError(f"{key} must be a whole number") from None
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
        raise ValueError(f"{key} must be on or off")
    if kind == "list[str]":
        items = value if isinstance(value, list) else re.split(r"[,\n]", str(value or ""))
        return [str(i).strip() for i in items if str(i).strip()]
    return str(value if value is not None else "").strip()


def _can_sync(plugin):
    return getattr(plugin, "enabled", True) and "sync" in plugin.manifest.capabilities


def _sync_unavailable(slug):
    if _sync_jobs.get(slug, {}).get("state") == "running":
        return "A sync is already running for this plugin."
    if sum(job["state"] == "running" for job in _sync_jobs.values()) >= _MAX_ACTIVE_SYNC_JOBS:
        return "ROMarr is syncing other plugins. Try again when one finishes."
    return ""


def _sync_host(match):
    try:
        url = urlsplit(match[0])
        return f"{url.scheme}://{url.hostname}" if url.hostname else "source URL"
    except ValueError:
        return "source URL"


def _sync_text(value):
    if not isinstance(value, str):
        return ""
    return _SYNC_URL.sub(_sync_host, value[:4096])[:300]


def _sync_result(result):
    """Return only the fields the dashboard displays."""
    sources = []
    rows = result.get("sources")
    if isinstance(rows, list):
        for row in rows[:100]:
            if not isinstance(row, dict):
                continue
            sources.append({
                "name": _sync_text(row.get("name")),
                "url": _sync_text(row.get("url")),
                "ok": row.get("ok") is True,
                "error": _sync_text(row.get("error")),
                **{key: row[key] for key in ("entries", "skipped", "indexes")
                   if type(row.get(key)) is int and row[key] >= 0},
            })
    return {"ok": result.get("ok", True) is True, "sources": sources}


def _start_sync_locked(plugin):
    slug = plugin.slug
    job = {"state": "running", "done": 0, "total": 0, "message": "Starting sync"}
    _sync_jobs[slug] = job
    _sync_jobs.move_to_end(slug)
    if len(_sync_jobs) > _MAX_SAVED_SYNC_JOBS:
        oldest_result = next(key for key, value in _sync_jobs.items() if value["state"] != "running")
        del _sync_jobs[oldest_result]

    def progress(done, total, message):
        with _lock:
            job.update(done=done, total=total, message=_sync_text(message))

    def work():
        try:
            # Load the settings that were committed before this job was queued.
            result = _sync_result(hub.sync_plugin(_registry().get(slug), progress))
        except Exception as exc:  # noqa: BLE001 - never include plugin stderr or credentials
            log.warning("plugin sync failed for %s: %s", slug, type(exc).__name__)
            with _lock:
                job.update(state="error", message="Sync failed. Check that the plugin is enabled, "
                           "its settings are valid and its sources are reachable.")
        else:
            with _lock:
                job.update(state="done", result=result,
                           message="Sync complete." if result["ok"] else "Sync finished with errors.")

    try:
        threading.Thread(target=work, name=f"plugin-sync-{slug}", daemon=True).start()
    except RuntimeError:
        job.update(state="error", message="ROMarr could not start the sync worker.")


def sync_status(slug):
    with _lock:
        return {"ok": True, **_sync_jobs.get(slug, {"state": "idle"})}


def disable(slug):
    with _lock:
        if _sync_jobs.get(slug, {}).get("state") == "running":
            return {"ok": False, "error": "Wait for the current sync before disabling this plugin."}
        return hub.disable(slug)


def start_sync(slug):
    with _lock:
        try:
            plugin = _registry().get(slug)
        except Exception:  # noqa: BLE001 - registry has platform-specific error types
            return {"ok": False, "error": "The plugin is no longer installed."}
        if not _can_sync(plugin):
            return {"ok": False, "error": "Enable a plugin that supports sync."}
        unavailable = _sync_unavailable(slug)
        if unavailable:
            return {"ok": False, "error": unavailable}
        _start_sync_locked(plugin)
    return {"ok": True}


def save(slug: str, values: dict | None = None, secrets: dict | None = None,
         clear: list | None = None) -> dict:
    """Save settings. Every value is checked before anything is written."""
    values, secrets, clear = values or {}, secrets or {}, list(clear or [])
    with _lock:
        try:
            registry = _registry()
            plugin = registry.get(slug)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{slug} is not installed: {exc}"}
        should_sync = _can_sync(plugin)
        if should_sync or _sync_jobs.get(slug, {}).get("state") == "running":
            unavailable = _sync_unavailable(slug)
            if unavailable:
                return {"ok": False, "error": unavailable}
        schema = dict(getattr(plugin.manifest, "config_schema", None) or {})
        kinds = {k: str((s or {}).get("type") or "str") for k, s in schema.items()}
        config = dict(getattr(plugin, "config", None) or {})
        try:
            for key, value in values.items():
                if key not in kinds:
                    raise ValueError(f"{slug} has no setting called {key}")
                if kinds[key] == "secret":
                    raise ValueError(f"{key} is a secret; send it as a secret")
                config[key] = _coerce(kinds[key], key, value)
            for key in list(secrets) + clear:
                if kinds.get(key) != "secret":
                    raise ValueError(f"{slug} has no secret called {key}")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        try:
            store = _secret_store() if (secrets or clear) else None
            for key, value in secrets.items():
                if str(value or "").strip():
                    store.set(slug, key, str(value))
            for key in clear:
                store.delete(slug, key)
                config.pop(key, None)
            registry.set_config(slug, config)
        except Exception as exc:  # noqa: BLE001 - surfaced to the operator
            return {"ok": False, "error": f"could not save {slug}'s settings: {exc}"}
        if should_sync:
            _start_sync_locked(plugin)
            return {"ok": True, "sync": True}
    return {"ok": True}


def _lines(result: dict, limit: int = 60) -> list[str]:
    text = (result.get("out") or "") + ("\n" + result["err"] if result.get("err") else "")
    return [line for line in text.splitlines() if line.strip()][:limit]


def run(slug: str, action: str, *, query: str = "", platform: str = "",
        rom_id: str = "", source_id: str = "") -> dict:
    """Use the plugin from its page: search, enrich, or list what it offers."""
    try:
        plugin = _registry().get(slug)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{slug} is not installed: {exc}"}
    caps = set(getattr(plugin.manifest, "capabilities", None) or {})
    if action == "search":
        if "search" not in caps:
            return {"ok": False, "error": f"{slug} does not search"}
        if not query.strip():
            return {"ok": False, "error": "Type something to search for"}
        rows, error = hub.search(query.strip(), platform.strip() or None, TRY_LIMIT, only=slug)
        results = []
        for row in rows[:TRY_LIMIT]:
            result = {key: row.get(key) for key in ("title", "platform", "size_bytes", "url")}
            extra = row.get("extra")
            if isinstance(extra, dict) and extra.get("downloadable") == "browser":
                result["browser_assisted"] = True
            results.append(result)
        return {"ok": not error, "error": error, "rows": results}
    if action == "enrich":
        if "metadata" not in caps:
            return {"ok": False, "error": f"{slug} does not add metadata"}
        if not re.fullmatch(r"\d{1,12}", rom_id.strip()):
            return {"ok": False, "error": "Enter the RomM game id (a number)"}
        args = ["enrich", slug, rom_id.strip()]
        source_id = source_id.strip()
        if source_id:
            # The plugin's own override: an exact filename, title or hash for
            # when the library's name or a zipped file's hash cannot match.
            if len(source_id) > 300 or any(c in source_id for c in "\r\n\x00"):
                return {"ok": False, "error": "The exact name or hash is too long or has line breaks"}
            args += ["--source-id", source_id]
        result = hub._run_cli(*args, timeout=300)
        return {"ok": bool(result.get("ok")), "lines": _lines(result)}
    if action in ("cores", "assets", "firmware"):
        if action not in caps:
            return {"ok": False, "error": f"{slug} does not list {action}"}
        result = hub._run_cli(action, "list", slug, timeout=300)
        return {"ok": bool(result.get("ok")), "lines": _lines(result, 400)}
    return {"ok": False, "error": f"unknown action {action!r}"}
