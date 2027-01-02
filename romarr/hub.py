"""ROMarr's window onto ROM Hub — the plugin layer of the Cartridge ecosystem.

ROMarr acquires games; ROM Hub is where the *sources* it can acquire from live,
as sandboxed, backend-agnostic plugins. This module is the thin bridge: it reads
the Hub's plugin catalogue and installed state through the Hub's own Python API
(the same one its CLI uses), so the ROMarr UI can show every plugin, install one,
and turn it on or off — without ROMarr reimplementing any of the Hub's logic.

Everything here is read-through-then-act: the source of truth stays the Hub's
registry on disk (`$ROM_HUB_HOME`). ROMarr never edits it directly.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import dataclasses
import hashlib
import logging
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse
from . import payload_guard
from .libraries import initial_library_kind, lite_install
from .platforms import resolve, same_machine

log = logging.getLogger(__name__)

_FLARESOLVERR_LOCK = threading.Lock()
_FLARESOLVERR_URL = ""


def configure_flaresolverr(url: str | None) -> None:
    """Set the operator-configured FlareSolverr URL for host-side Hub HTTP."""
    global _FLARESOLVERR_URL
    with _FLARESOLVERR_LOCK:
        _FLARESOLVERR_URL = str(url or "").strip().rstrip("/")


_GITHUB_TOKEN_LOCK = threading.Lock()
_GITHUB_TOKEN = ""


def configure_github_token(token: str | None) -> None:
    """Set the GitHub token ROM Hub's host fetcher sends to api.github.com.

    ROM Hub reads ROM_HUB_GITHUB_TOKEN, and only ever sends it on GET
    requests to api.github.com. Without one, every plugin that lists GitHub
    releases or files shares the anonymous 60-requests-an-hour limit of the
    whole network's public address. Applied to ROMarr's own environment for
    the in-process search, and to the Hub CLI's through `_host_env`; plugin
    subprocesses never see it.
    """
    global _GITHUB_TOKEN
    value = str(token or "").strip()
    with _GITHUB_TOKEN_LOCK:
        _GITHUB_TOKEN = value
        if value:
            os.environ["ROM_HUB_GITHUB_TOKEN"] = value
        else:
            os.environ.pop("ROM_HUB_GITHUB_TOKEN", None)


def github_token_set() -> bool:
    with _GITHUB_TOKEN_LOCK:
        return bool(_GITHUB_TOKEN or os.environ.get("ROM_HUB_GITHUB_TOKEN", "").strip())


def flaresolverr_url() -> str:
    """Return the active FlareSolverr URL from settings or environment."""
    with _FLARESOLVERR_LOCK:
        configured = _FLARESOLVERR_URL
    return configured or os.environ.get("ROM_HUB_FLARESOLVERR_URL", "").strip().rstrip("/")


def _build_fetcher(HttpxFetcher, *, timeout: float | None = None, transport=None):
    """Construct HttpxFetcher, passing flaresolverr_url when supported."""
    kwargs = {"transport": transport}
    if timeout is not None:
        kwargs["timeout"] = timeout
    solver = flaresolverr_url()
    if solver:
        try:
            return HttpxFetcher(**kwargs, flaresolverr_url=solver)
        except TypeError:
            pass
    return HttpxFetcher(**kwargs)


def _wrap_download_transport(base_transport):
    """Wrap an httpx download transport with FlareSolverr when configured.

    For binary downloads, solving a Cloudflare challenge must retry the
    original request against the inner transport using the cached clearance
    cookie rather than returning the solver's HTML wrapper page as the file.
    """
    solver = flaresolverr_url()
    if not solver:
        return base_transport
    try:
        import httpx
        from rom_hub.flaresolverr import (
            FlareSolverrTransport,
            is_cloudflare_challenge,
            normalize_flaresolverr_url,
        )
        normalized = normalize_flaresolverr_url(solver)
        if not normalized:
            return base_transport

        class _BinaryDownloadSolverTransport(FlareSolverrTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.scheme != "https" or request.extensions.get("rom_hub_bypass_solver"):
                    return self._inner.handle_request(request)
                req = self._apply_cached(request)
                response = self._inner.handle_request(req)
                if request.method.upper() != "GET" or response.status_code not in (403, 503):
                    return response
                body = response.read()
                if not is_cloudflare_challenge(response.status_code, response.headers, body):
                    return httpx.Response(
                        status_code=response.status_code,
                        headers=response.headers,
                        content=body,
                        request=req,
                    )
                response.close()
                self._solve(str(request.url))
                return self._inner.handle_request(self._apply_cached(request))

        return _BinaryDownloadSolverTransport(normalized, inner=base_transport)
    except Exception:
        return base_transport

# ROM Hub keeps its state (catalog cache, installed plugins) under this home.
# ROMarr gives it a stable directory it owns so state survives restarts.
def _default_home() -> Path:
    """Where ROM Hub keeps its state when nothing says otherwise.

    /opt/romarr is the Linux convention (Docker, LXC, the systemd unit). A
    source install on macOS cannot write there, so plugin installs failed with
    "Permission denied: '/opt/romarr'". Off Linux, a ROM Hub folder beside
    ROMarr's own data file is used instead, unless an older install already
    keeps its plugins in the legacy place.
    """
    legacy = Path("/opt/romarr/.rom-hub")
    data = os.environ.get("ROMARR_DATA", "").strip()
    if sys.platform.startswith("linux") or not data or legacy.exists():
        return legacy
    return Path(data).expanduser().parent / "rom-hub"


HOME = Path(os.environ.get("ROM_HUB_HOME") or _default_home())
os.environ.setdefault("ROM_HUB_HOME", str(HOME))
# ROM_HUB_ALLOW_UNSANDBOXED is deliberately NOT set here. It used to be pinned
# to "1" at import time, before the Hub grew a seccomp sandbox -- which meant
# any in-process Hub call saw the flag and ran plugins with no confinement at
# all. `_plugin_env()` below is the only place that may opt out, and only when
# the sandbox genuinely cannot be installed. Asked for, never assumed.


def _backend_env() -> dict:
    """Share backend connection details; credentials require an explicit grant.

    ROMarr already knows which library it files into and how to authenticate to
    it; the Hub needs the same thing to run `import` and `enrich`. Left to
    itself the Hub reads its own variables and finds nothing, so a plugin
    installed from the Hub tab could be listed but never used. The names differ
    by one word -- ROMarr reads ROMM_USERNAME, the Hub reads ROMM_USER -- so the
    mapping is explicit rather than assumed.
    """
    kind = initial_library_kind(os.environ)
    if lite_install(os.environ) and kind == "folder":
        return {}
    env = {}
    url = os.environ.get("LIBRARY_URL") or os.environ.get("ROMM_URL", "")
    user = os.environ.get("LIBRARY_USERNAME") or os.environ.get("ROMM_USERNAME", "")
    pw = os.environ.get("LIBRARY_PASSWORD") or os.environ.get("ROMM_PASSWORD", "")
    if url:
        env["ROMM_URL"] = url
        env["ROM_HUB_BACKEND"] = kind
    if os.environ.get("ROMARR_PLUGIN_BACKEND_CREDENTIALS") == "1":
        if user:
            env["ROMM_USER"] = user
        if pw:
            env["ROMM_PASSWORD"] = pw
    elif url:
        # Embedded URL credentials are the same grant as a separate password.
        from urllib.parse import urlsplit, urlunsplit
        try:
            parts = urlsplit(url)
        except ValueError:
            env.pop("ROMM_URL", None)
        else:
            env["ROMM_URL"] = urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                                          parts.path, "", ""))
    return env


def _import():
    """Import the Hub lazily so ROMarr still starts if it isn't installed."""
    # Python caches each site-packages directory listing, so without this a
    # `pip install rom-hub` made while ROMarr is running stays invisible until
    # a restart -- the Hub tab just keeps saying it is not installed.
    import importlib
    importlib.invalidate_caches()
    from rom_hub import catalog_sources, registry  # noqa: WPS433
    return catalog_sources, registry


def available() -> bool:
    """Report whether this runtime can use the separately installed plugin host."""
    try:
        _import()
        return True
    except Exception:
        return False


def _read_plugin_state(home: Path) -> dict:
    """Read registry metadata independently of plugin manifests."""
    try:
        state = _json.loads((home / "state.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError("plugin registry must be an object")
    return state


def _inspect_registry(registry) -> tuple[dict, dict]:
    """Keep usable plugins visible when a registered manifest cannot load."""
    reg = registry.Registry(HOME)
    if not hasattr(reg, "state_path"):
        return {plugin.slug: plugin for plugin in reg.installed()}, {}
    state = _read_plugin_state(HOME)
    valid_slugs = {slug for slug in state if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug)}
    if len(valid_slugs) == len(state) and all(isinstance(entry, dict) for entry in state.values()):
        try:
            return {plugin.slug: plugin for plugin in reg.installed()}, {}
        except Exception:
            # Inspect individual entries so the damaged one is reported below.
            pass
    healthy, broken = {}, {}
    for slug, entry in sorted(state.items()):
        if slug not in valid_slugs:
            log.warning("ignored a plugin registry entry with an invalid slug")
            continue
        try:
            if not isinstance(entry, dict):
                raise ValueError("invalid plugin registry entry")
            healthy[slug] = reg.get(slug)
        except Exception as exc:
            log.warning("could not load registered plugin %s: %s", slug, type(exc).__name__)
            problem = "ROMarr could not load this plugin's manifest or registry entry."
            try:
                (reg.plugins_dir / slug / "manifest.toml").stat()
            except FileNotFoundError:
                problem = "The plugin folder or manifest is missing."
            except OSError:
                problem = "ROMarr could not access the plugin files."
            broken[slug] = {
                "broken": True,
                "repair_available": isinstance(entry, dict) and bool(entry.get("source")),
                "problem": problem,
            }
    return healthy, broken


def _installed_slugs(registry):
    """Summarize installed manifests while keeping damaged plugins isolated."""
    healthy, _ = _inspect_registry(registry)
    result = {}
    for slug, plugin in healthy.items():
        manifest = getattr(plugin, "manifest", {}) or {}
        if isinstance(manifest, dict):
            metadata = manifest.get("plugin", manifest)
            version = metadata.get("version", "") if isinstance(metadata, dict) else ""
            published = metadata.get("published_at") if isinstance(metadata, dict) else None
        else:
            version = getattr(manifest, "version", "")
            published = getattr(manifest, "published_at", None)
        result[slug] = {
            "enabled": bool(getattr(plugin, "enabled", True)),
            "version": version,
            "published_at": published,
            "commit": (getattr(plugin, "commit", "") or "")[:8],
        }
    return result


def _uncatalogued(registered: dict, seen: set) -> list[dict]:
    """Show installed plugins absent from the catalogues."""
    extra = []
    for slug, plugin in registered.items():
        if slug in seen:
            continue
        manifest = plugin.manifest
        extra.append(_entry_item({
            "slug": slug,
            "name": getattr(manifest, "name", "") or slug,
            "version": getattr(manifest, "version", "") or "",
            "capabilities": sorted(getattr(manifest, "capabilities", None) or {}),
            "network": list(getattr(manifest, "network", None) or []),
            "description": "Installed outside the plugin catalogue.",
        }, origin="local", catalogue="", inst={"enabled": bool(plugin.enabled)}))
    return extra


#: The catalogue ROM Hub bundles, read directly where the Hub cannot run.
OFFICIAL_CATALOGUE_URL = ("https://raw.githubusercontent.com/BlizzHacker/rom-hub/"
                          "master/src/rom_hub/catalog/plugins.json")
_OFFICIAL_CACHE: dict = {}
_OFFICIAL_TTL = 6 * 3600
NO_RUNTIME = ("This build cannot run ROM Hub plugins. Install them on a ROMarr "
              "server or desktop install (Windows, Linux, macOS, Docker or a NAS) "
              "and open it from this device to search with them.")


def _summary(items: list[dict]) -> dict:
    """How many plugins come from where, so two installs' totals can be compared."""
    third = sorted({i["catalogue"] for i in items if i.get("origin") == "catalogue"})
    return {
        "official": sum(1 for i in items if i.get("origin") == "official"),
        "third_party": sum(1 for i in items if i.get("origin") == "catalogue"),
        "third_party_catalogues": third,
        "local": sum(1 for i in items if i.get("origin") == "local"),
    }


def _delivery_modes(capabilities: list[str] | tuple[str, ...]) -> list[str]:
    caps = set(capabilities or ())
    modes: list[str] = []
    if "importer" in caps:
        modes.extend(("direct", "jdownloader", "browser"))
    if "torrent" in caps and "torrent" not in modes:
        modes.append("torrent")
    if "stream" in caps and "browser" not in modes:
        modes.append("browser")
    if "search" in caps and not modes:
        modes.append("browser")
    return modes


def _semver_tuple(value: str) -> tuple[int, int, int] | None:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", str(value or "").strip())
    return tuple(int(g) for g in m.groups()) if m else None


def _entry_item(d: dict, *, origin: str, catalogue: str, inst: dict | None) -> dict:
    slug = d.get("slug")
    caps = list(d.get("capabilities") or [])
    plats = list(d.get("platforms") or [])
    listed_ver = str(d.get("version") or "")
    inst_ver = str((inst or {}).get("version") or "")
    a, b = _semver_tuple(inst_ver), _semver_tuple(listed_ver)
    return {
        "slug": slug,
        "name": d.get("name") or slug,
        "author": d.get("author") or "",
        "version": listed_ver,
        "installed_version": inst_ver,
        "update_available": bool(inst is not None and a and b and b > a),
        "repository": d.get("repository") or "",
        "capabilities": caps,
        "network": list(d.get("network") or []),
        "description": d.get("description") or "",
        "key_required": bool(d.get("key_required")),
        "platforms": plats,
        "installed": inst is not None,
        "enabled": inst["enabled"] if inst else False,
        "origin": origin,
        "catalogue": catalogue,
        "delivery_modes": _delivery_modes(caps),
        "safety": payload_guard.plugin_safety_profile(str(slug or ""), caps, plats),
    }


def official_catalogue(fetch=None) -> dict:
    """The official catalogue for an install that has no plugin runtime.

    Read-only: nothing here can be installed or run, and the page says so.
    Cached for six hours so browsing it is not a request per page view.
    """
    now = time.time()
    cached = _OFFICIAL_CACHE.get("body")
    if cached is not None and now - _OFFICIAL_CACHE.get("at", 0) < _OFFICIAL_TTL:
        body = cached
    else:
        try:
            if fetch is None:
                import requests
                response = requests.get(OFFICIAL_CATALOGUE_URL, timeout=15)
                response.raise_for_status()
                body = response.json()
            else:
                body = fetch(OFFICIAL_CATALOGUE_URL)
            _OFFICIAL_CACHE.update(body=body, at=now)
        except Exception as exc:                  # noqa: BLE001 - shown on the page
            if cached is None:
                return {"items": [], "runtime": False, "notice": NO_RUNTIME,
                        "error": f"could not read the official catalogue: {exc.__class__.__name__}"}
            body = cached
    rows = body.get("plugins", []) if isinstance(body, dict) else []
    items = [dict(_entry_item(r, origin="official", catalogue="bundled", inst=None),
                  runnable=False)
             for r in rows if isinstance(r, dict) and r.get("slug")]
    items.sort(key=lambda x: x["slug"])
    return {"items": items, "installed_count": 0, "total": len(items),
            "sources": _summary(items), "runtime": False,
            "notice": NO_RUNTIME, "error": None}


def plugins(*, local_only: bool = False) -> dict:
    """The whole plugin catalogue, annotated with install/enabled state.

    Shape mirrors ROMarr's other list endpoints: {"items": [...], "error": ...}.
    Each item is safe to render directly in the Hub tab. `origin` says where
    a plugin is listed -- the official catalogue, a catalogue the operator
    added, or nowhere (installed by hand) -- because "my server has 45 and my
    PC has 43" is a question about exactly that.
    """
    try:
        catalog_sources, registry = _import()
    except Exception as exc:
        if local_only:
            return {"items": [], "runtime": False, "notice": NO_RUNTIME, "error": None}
        fallback = official_catalogue()
        if fallback["items"]:
            fallback["notice"] = f"ROM Hub is not installed here ({exc.__class__.__name__}). " + NO_RUNTIME
            return fallback
        return {"items": [], "error": f"ROM Hub is not installed: {exc}"}

    try:
        if local_only:
            sources = [s for s in catalog_sources.read_sources(HOME) if not s.remote]
            merged = catalog_sources.load_all(HOME, sources=sources)
        else:
            merged = catalog_sources.load_all(HOME)
    except Exception as exc:
        return {"items": [], "error": f"could not read the plugin catalog: {exc}"}

    notice = ""
    try:
        healthy, broken = _inspect_registry(registry)
    except (OSError, ValueError) as exc:
        log.warning("could not read the plugin registry: %s", type(exc).__name__)
        healthy, broken = {}, {}
        notice = "ROMarr could not read the installed plugin registry. Check the server log."
    items = []
    for sourced in merged.entries:
        e = getattr(sourced, "entry", sourced)
        d = dataclasses.asdict(e) if dataclasses.is_dataclass(e) else dict(vars(e))
        source = getattr(sourced, "source", None)
        official = bool(getattr(source, "bundled", source is None))
        items.append(_entry_item(
            d, origin="official" if official else "catalogue",
            catalogue=str(getattr(source, "name", "") or ""),
            inst={
                "enabled": bool(healthy[d["slug"]].enabled),
                "version": str(getattr(healthy[d["slug"]].manifest, "version", "") or ""),
            } if d.get("slug") in healthy else None))
    seen = {item["slug"] for item in items}
    items.extend(_uncatalogued(healthy, seen))
    items.extend(_entry_item({"slug": slug}, origin="local", catalogue="", inst=None)
                 for slug in broken if slug not in seen)
    for item in items:
        if item["slug"] in broken:
            item.update(broken[item["slug"]], installed=True, enabled=False)
    items.sort(key=lambda item: (not item.get("broken"), not item["installed"], item["slug"]))
    return {
        "items": items,
        "installed_count": len(healthy),
        "updates_count": sum(1 for item in items if item.get("update_available")),
        "safety": payload_guard.safety_status(),
        "notice": notice,
        "total": len(items),
        "sources": _summary(items),
        "runtime": True,
        "error": None,
    }


#: Environment a plugin subprocess is allowed to inherit.
#:
#: It used to get `dict(os.environ, ...)` -- ROMarr's entire environment, which
#: is where ROMARR_API_KEY, ROMARR_PASSWORD, PROWLARR_API_KEY, QBITTORRENT_PASS
#: and LIBRARY_PASSWORD all live. A plugin needs a library to import into; it
#: has no business holding the key to ROMarr itself or the password to the
#: torrent client, and "it is probably fine" is not a trust boundary.
#:
#: Only what a process needs to run at all is passed through, plus the library
#: credentials `_backend_env` hands over deliberately. Anything else a plugin
#: wants has to be configured on the plugin.
_ENV_PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                    "SYSTEMROOT", "TEMP", "TMP",
                    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                    "http_proxy", "https_proxy", "no_proxy")




def sandbox_state() -> tuple[bool, str]:
    """Whether ROM Hub can confine a plugin here, and why not if it cannot.

    The Hub runs each plugin as a subprocess whose only route outward is an RPC
    back to the host, checked against the hosts that plugin declared. That
    boundary is enforced by a seccomp filter, and the filter needs Linux and
    `pyseccomp`. Both are ordinary to have; neither was installed, so ROMarr
    had been opting out of the whole mechanism.

    Reported rather than assumed, so the Plugins page can say which of the two
    states an install is actually in.
    """
    try:
        from rom_hub.sandbox import probe
    except Exception as err:  # noqa: BLE001 - the Hub may not be installed
        return False, f"ROM Hub is not available ({err.__class__.__name__})"
    try:
        return probe()
    except Exception as err:  # noqa: BLE001
        detail = str(err).strip()
        suffix = f": {detail}" if detail else ""
        return False, f"sandbox probe failed: {err.__class__.__name__}{suffix}"


def _host_env() -> dict:
    """Build the sanitized environment for trusted host helpers."""
    env = {name: os.environ[name] for name in _ENV_PASSTHROUGH
           if name in os.environ}
    env["ROM_HUB_HOME"] = str(HOME)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(_backend_env())
    token = os.environ.get("ROM_HUB_GITHUB_TOKEN", "").strip()
    if token:
        env["ROM_HUB_GITHUB_TOKEN"] = token
    return env


def _confinement_possible() -> bool:
    """Seccomp exists only on Linux; elsewhere there is nothing to install.

    On Android plugins run on a thread of the app's own interpreter (there is
    no second Python to start), and a seccomp filter there would confine the
    whole app, so there is nothing to install either.
    """
    return sys.platform.startswith("linux") and not _no_second_interpreter()


def _sandbox_policy(*, warn: bool = True) -> bool:
    """Require confinement wherever it can exist, unless the operator opts out.

    On Linux a missing filter is a fixable deployment gap, so plugins are
    refused until it is fixed or explicitly waived. Windows and macOS have no
    seccomp at all; refusing there would only remove the plugin feature the
    desktop apps ship, so plugins run unconfined with a warning, as before.
    """
    ok, why = sandbox_state()
    if ok:
        return False
    if not _confinement_possible():
        if warn:
            log.warning("running plugins WITHOUT confinement: %s; seccomp is Linux-only, "
                        "so plugins on this system have no network or exec boundary", why)
        return True
    if os.environ.get("ROMARR_ALLOW_UNSANDBOXED_PLUGINS") != "1":
        raise RuntimeError(
            "ROM Hub plugin confinement is unavailable: " + why
            + ". Install Linux pyseccomp or explicitly set "
            "ROMARR_ALLOW_UNSANDBOXED_PLUGINS=1 to allow no confinement.")
    if warn:
        log.warning("running plugins WITHOUT confinement by explicit operator choice: %s", why)
    return True


def _plugin_secrets(plugin) -> dict:
    """The plugin's saved `secret` settings, resolved the way the Hub CLI does.

    ROM Hub keeps secrets out of `state.json` and hands them to a plugin
    only in its start-up frame. The CLI does that through `prepare_secrets`;
    ROMarr's own in-process starts (search, torrent resolve, download plan)
    did not, so a plugin whose key was saved -- Demozoo, CurseForge, Nexus
    Mods, GitHub Games, Mister Download Manager -- ran as if it had none.
    A store that cannot be read means no secrets, never a failed search.
    """
    try:
        from rom_hub.cli import prepare_secrets
    except Exception:  # noqa: BLE001 - an older Hub without secret support
        return {}
    try:
        return prepare_secrets(plugin, HOME)
    except Exception as exc:  # noqa: BLE001 - logged; the plugin runs keyless
        log.warning("could not read saved secrets for %s: %s",
                    getattr(plugin, "slug", "?"), type(exc).__name__)
        return {}


def _plugin_env() -> dict:
    """Apply the same fail-closed policy to the Hub CLI and worker bridge."""
    env = _host_env()
    if _sandbox_policy():
        env["ROM_HUB_ALLOW_UNSANDBOXED"] = "1"
    return env


# The pinned Hub Registry stages the fetched ref before it changes the
# installation. Enforce the reviewed revision and slug at that boundary,
# while letting Registry.install preserve the user's original tracking ref.
_VERIFIED_PLUGIN_INSTALL = """
import sys
from rom_hub import cli, registry

expected_slug, expected_commit, installed_commit, original_ref = sys.argv[1:5]

class VerifiedRegistry(registry.Registry):
    def _fetch(self, source, ref, staging):
        super()._fetch(source, ref, staging)
        resolved = registry._git(["rev-parse", "HEAD"], cwd=staging)
        if resolved.returncode or resolved.stdout.strip() != expected_commit:
            raise registry.RegistryError("The replacement ref changed before installation.")
        if registry.load_manifest(staging / "manifest.toml").slug != expected_slug:
            raise registry.RegistryError("The replacement contains a different plugin.")
        if installed_commit != expected_commit:
            shallow = registry._git(["rev-parse", "--is-shallow-repository"], cwd=staging)
            if shallow.returncode:
                raise registry.RegistryError("Could not verify the replacement history.")
            if shallow.stdout.strip() == "true":
                fetched = registry._git(["fetch", "--quiet", "--unshallow", "--", source, ref or "HEAD"],
                                        cwd=staging)
                if fetched.returncode:
                    raise registry.RegistryError("Could not read the replacement history.")
            ancestry = registry._git(["merge-base", "--is-ancestor", installed_commit, expected_commit],
                                     cwd=staging)
            if ancestry.returncode == 1:
                raise registry.RegistryError("The replacement history does not contain the installed commit.")
            if ancestry.returncode:
                raise registry.RegistryError("Could not verify the replacement history.")

    def _write_state(self, state):
        if original_ref:
            state[expected_slug]["romarr_original_ref"] = original_ref
        super()._write_state(state)

cli.Registry = VerifiedRegistry
sys.exit(cli.main(sys.argv[5:]))
"""


def _run_cli(*args, timeout=180, verified_install=None, original_ref=""):
    """Run the Hub CLI in ROMarr's own interpreter and capture the result.

    Install/enable/disable are one-shot operations the Hub already implements;
    shelling out to its entry point is the honest way to reuse them without
    copying the registry-mutation code here.

    `_plugin_env()` refuses automatic fallback when confinement is unavailable.
    This CLI manages installed plugin state; search and fetch workers use the
    Hub's seccomp boundary and ROMarr's trusted interpreter startup adapter.
    Backend credentials are shared only after an explicit operator grant.
    """
    import subprocess
    import sys
    # The Hub ships a `rom-hub` console script next to the interpreter; it has no
    # `python -m rom_hub` entry point. Prefer the script; fall back to the CLI
    # module's main() if the script isn't on PATH.
    if _no_second_interpreter():
        if verified_install is not None:
            return {"ok": False, "out": "", "code": -1,
                    "err": ("Checking a plugin update against its history needs git, which "
                            "this app does not have. Remove the plugin and install it again "
                            "to get the new version.")}
        return _run_cli_in_process(args)
    script = Path(sys.executable).with_name("rom-hub")
    if verified_install is not None:
        cmd = [sys.executable, "-c", _VERIFIED_PLUGIN_INSTALL, *verified_install, original_ref, *args]
    elif script.exists():
        cmd = [str(script), *args]
    else:
        cmd = [sys.executable, "-c",
               "import sys; from rom_hub.cli import main; sys.exit(main())", *args]
    try:
        env = _plugin_env()
    except RuntimeError as exc:
        return {"ok": False, "out": "", "err": str(exc), "code": -1}
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        ok = p.returncode == 0
        return {"ok": ok, "out": (p.stdout or "").strip(),
                "err": (p.stderr or "").strip(), "code": p.returncode}
    except subprocess.TimeoutExpired:
        return {"ok": False, "out": "", "err": "timed out", "code": -1}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "out": "", "err": str(exc), "code": -1}


def _no_second_interpreter() -> bool:
    """Android's embedded Python cannot start another Python process."""
    return (os.environ.get("ROMARR_ANDROID") == "1" or sys.platform == "android"
            or not sys.executable)


_IN_PROCESS_CLI = threading.Lock()


def _run_cli_in_process(args) -> dict:
    """The Hub CLI on this interpreter, for Android, where no subprocess can run it.

    The CLI reads its settings from the environment, so the same sanitised
    environment a subprocess would get is applied for the length of the call
    and then put back, one call at a time. Plugins themselves still run
    through ROM Hub's host, which runs them on a thread here.
    """
    import contextlib
    import io

    try:
        env = _plugin_env()
    except RuntimeError as exc:
        return {"ok": False, "out": "", "err": str(exc), "code": -1}
    with _IN_PROCESS_CLI:
        saved = {name: os.environ.get(name) for name in env}
        out, err = io.StringIO(), io.StringIO()
        try:
            os.environ.update(env)
            from rom_hub import cli  # noqa: WPS433
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main([str(arg) for arg in args])
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        except Exception as exc:  # noqa: BLE001 - reported like a failed subprocess
            err.write(f"{type(exc).__name__}: {exc}")
            code = 1
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    code = int(code or 0)
    return {"ok": code == 0, "out": out.getvalue().strip(),
            "err": err.getvalue().strip(), "code": code}


def install(slug: str) -> dict:
    """Install one catalog plugin.

    `plugin install` is non-interactive and takes no confirmation flag; the
    trust warning a human needs is shown in the UI before the button is pressed.
    """
    with plugin_update_guard() as acquired:
        if not acquired:
            return {"ok": False, "busy": True, "out": "",
                    "err": "Wait for the current plugin operation to finish.", "code": -1}
        result = _run_cli("plugin", "install", slug)
        if not result.get("ok"):
            from .preinstalled_plugins import DEFAULT_PLUGIN_FALLBACKS
            fallback = DEFAULT_PLUGIN_FALLBACKS.get(str(slug or "").strip().lower())
            if fallback is not None:
                mirror_repo, expected_commit = fallback
                log.warning(
                    "primary catalog install failed for %s; trying verified mirror %s@%s",
                    slug, mirror_repo, expected_commit,
                )
                result = _run_cli("plugin", "install", mirror_repo, "--ref", expected_commit)
        return result


def plugin_sources(*, require_readable: bool = False) -> dict:
    """slug -> {source, ref, commit} for every installed plugin.

    The registry's state.json records what each plugin was installed FROM
    (git URL or catalog slug) and the commit it resolved to, which is exactly
    what an update needs: re-run that install, and the Hub's own copy-first,
    swap-second staging makes it atomic.
    """
    out: dict[str, dict] = {}
    try:
        state = _read_plugin_state(HOME)
    except (OSError, ValueError):
        if require_readable:
            raise
        return out
    for slug, entry in state.items():
        if isinstance(entry, dict):
            out[slug] = {
                "source": str(entry.get("source") or ""),
                "ref": str(entry.get("ref") or "") or None,
                "commit": str(entry.get("commit") or ""),
            }
            original_ref = entry.get("romarr_original_ref")
            if (isinstance(original_ref, str) and original_ref and
                    out[slug]["ref"] == out[slug]["commit"] and re.fullmatch(r"[0-9a-f]{40}", out[slug]["commit"])):
                out[slug]["original_ref"] = original_ref
    return out


def _plugin_check_results() -> dict:
    try:
        results = _json.loads((HOME / "update-checks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return results if isinstance(results, dict) else {}


def _plugin_identity(info):
    identity = _json.dumps([info["source"], info["ref"], info["commit"]])
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def installed_plugin_details() -> dict:
    """Return update sources with versions read from installed manifests."""
    sources = plugin_sources()
    if not sources:
        return sources
    checks = _plugin_check_results()
    for name, source in sources.items():
        check = checks.get(name)
        if isinstance(check, dict) and check.get("installed") == _plugin_identity(source):
            source["update_check"] = {key: check[key] for key in
                                      ("status", "last_success", "last_success_status", "offered_revision") if key in check}
    try:
        _, registry = _import()
        installed = _installed_slugs(registry)
    except Exception:
        log.warning("Could not read installed plugin manifests")
        return sources
    for name, source in sources.items():
        version = installed.get(name, {}).get("version")
        if isinstance(version, str) and version.strip():
            source["version"] = version.strip()
            published = installed.get(name, {}).get("published_at")
            if isinstance(published, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[0-9:+Z.-]+)?", published):
                source["published_at"] = published
    return sources


_plugin_update_lock = threading.Lock()
_plugin_batch_state_lock = threading.Lock()
_plugin_batch_running = False
_plugin_batch_generation = 0
_PLUGIN_RECEIPT_LIMIT = 8
_plugin_update_receipts = {}

# ROM Hub's published catalogue moves. Match both the installed slug and
# recorded repository so a custom installation cannot be redirected by name.
_ROMARR_PLUGIN_MOVES = frozenset((
    "aminet", "archive-org", "c-bios", "compressatorium", "curseforge", "demozoo",
    "discover-discords", "emulators", "emutos", "exo2romm", "game-communities", "game-manuals",
    "game-trailers", "gamebanana", "gamefaqs", "gamesgames", "github-games", "hasheous",
    "homebrew", "if-archive", "igir", "itch-io", "libretro-cheats", "libretro-content",
    "libretro-cores", "libretro-database", "libretro-overlays", "libretro-thumbnails", "ludusavi",
    "moddb", "modrinth", "nexusmods", "open-bios", "open-shop-channel", "openvgdb",
    "retroachievements", "retroarch-autoconfig", "scummvm-freeware", "strategywiki",
    "thunderstore", "universal-db", "webmulator", "youtube-tutorials",
))
_MOVEWEIGHT_PLUGIN_MOVES = frozenset((
    "arcade-punks", "downloaders", "emuparadise", "ggn",
    "hosters", "indexers", "mdm", "nointro-archive", "repacks", "retrostic", "romulation",
    "torrents", "usenet",
))
_PLUGIN_MOVE_EXCEPTIONS = {
    ("minerva-archive", "https://github.com/blizzhacker/rom-hub-minerva"):
        "https://git.moveweight.com/BlizzHacker/rom-hub-minerva",
    ("switchfoil", "https://github.com/matthewdesouza/rom-hub-switchfoil"):
        "https://git.moveweight.com/BlizzHacker/rom-hub-switchfoil",
    ("theromdepot", "https://git.romarr.app/romarr/rom-hub-theromdepot"):
        "https://git.moveweight.com/BlizzHacker/rom-hub-theromdepot",
    ("vimm-net", "https://github.com/blizzhacker/rom-hub-vimm"):
        "https://git.moveweight.com/BlizzHacker/rom-hub-vimm",
}


def _replacement_plugin_source(slug, source):
    """Look up the published replacement for an exact legacy install."""
    match = re.fullmatch(r"https://([a-z0-9.-]+)(?::443)?(/[a-z0-9_-]+/[a-z0-9_.-]+)/?",
                         source, flags=re.ASCII | re.IGNORECASE)
    if not match:
        return None
    original = ("https://" + match[1] + match[2]).lower().removesuffix(".git")
    destination = _PLUGIN_MOVE_EXCEPTIONS.get((slug, original))
    if destination:
        return destination
    repository = f"rom-hub-{slug}"
    if original != f"https://github.com/blizzhacker/{repository}":
        return None
    if slug in _ROMARR_PLUGIN_MOVES:
        return f"https://git.romarr.app/romarr/{repository}"
    if slug in _MOVEWEIGHT_PLUGIN_MOVES:
        return f"https://git.moveweight.com/BlizzHacker/{repository}"
    return None



def _plugin_update_target(info, catalogue):
    """Resolve the recorded source to a supported HTTPS repository and ref."""
    from urllib.parse import urlsplit
    from .catalogue import PRIVATE_FORGE_CATALOGS

    source, ref = info["source"], info["ref"]
    if source in catalogue:
        entry = catalogue[source]
        source, ref = entry.install, ref or entry.ref
    if not isinstance(source, str):
        return None
    match = re.fullmatch(r"https://([a-zA-Z0-9.-]+)/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_.-]+)/?", source)
    if not match:
        return None
    host, owner, repo = match.groups()
    host = host.lower()
    repo = repo.removesuffix(".git")
    if not repo or repo in (".", ".."):
        return None
    repository = f"{owner}/{repo}"
    if host == "github.com":
        return host, repository.lower(), ref
    if any(host == urlsplit(url).hostname for url in PRIVATE_FORGE_CATALOGS.values()):
        return host, repository, ref
    return None


def _verify_plugin_revision(repository, ref, *, token, deadline):
    """Look up the commit at a GitHub repository's recorded ref."""
    from urllib.parse import quote
    from . import release_controls

    if ref:
        reply = release_controls._get("/commits/" + quote(ref, safe=""), repository=repository,
                                      token=token, deadline=deadline)
    else:
        rows = release_controls._get("/commits?per_page=1", repository=repository,
                                     token=token, deadline=deadline)
        reply = rows[0] if isinstance(rows, list) and rows else None
    revision = reply.get("sha") if isinstance(reply, dict) else None
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Could not verify the plugin revision")
    return revision


def _verify_forge_plugin_revision(host, repository, ref, *, deadline):
    """Read a public forge's commit without following redirects or sending credentials."""
    from .github_metadata import read_public_https_json

    params = {"limit": 1}
    if ref:
        params["sha"] = ref
    rows = read_public_https_json(f"https://{host}/api/v1/repos/{repository}/commits",
                                 params=params, deadline=deadline)
    row = rows[0] if isinstance(rows, list) and rows else None
    revision = row.get("sha") if isinstance(row, dict) else None
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Could not verify the plugin revision")
    return revision


def _bare_ref(ref) -> bool:
    """A saved ref that is neither refs/heads/, refs/tags/ nor a commit SHA.

    The retired repository could have meant a branch or a tag by it, so a
    migration never lets it advance: it is pinned to the installed commit.
    """
    return bool(ref) and not str(ref).startswith(("refs/heads/", "refs/tags/")) \
        and not re.fullmatch(r"[0-9a-fA-F]{40}", str(ref))


def _verify_plugin_move(target, installed, revision, *, deadline):
    """Allow a saved branch to advance only when it retains the installed commit.

    A bare legacy ref (`main`, `v1.0`) is checked for ancestry only: the
    replacement must still contain the installed commit. The caller then
    pins the plugin to that commit rather than advancing it.
    """
    from urllib.parse import quote
    from .github_metadata import read_public_https_json

    if revision is None or not re.fullmatch(r"[0-9a-f]{40}", installed):
        return False
    host, repository, ref = target
    if revision == installed:
        return True
    api = f"https://{host}/api/v1/repos/{repository}"
    if ref and not _bare_ref(ref):
        # A tag on the replacement forge cannot prove what the old tag was.
        # A bare name (state stores bare tags and branches the same way) is
        # checked for ancestry below and then pinned, never advanced.
        if not ref.startswith("refs/heads/"):
            return False
        branch = ref.removeprefix("refs/heads/")
        branch_info = read_public_https_json(f"{api}/branches/{quote(branch, safe='')}",
                                            params={}, deadline=deadline)
        if not isinstance(branch_info, dict) or branch_info.get("name") != branch:
            return False
        tip = branch_info.get("commit")
        if not isinstance(tip, dict) or tip.get("id") != revision:
            return False
    # A reverse comparison is empty only when the old commit adds no history.
    comparison = read_public_https_json(f"{api}/compare/{revision}...{installed}",
                                       params={}, deadline=deadline)
    if (not isinstance(comparison, dict) or type(comparison.get("total_commits")) is not int
            or comparison["total_commits"] != 0 or comparison.get("commits") != []):
        return False
    # A forge can return an empty comparison for disconnected histories.
    # A real fast-forward must also contain commits in the other direction.
    forward = read_public_https_json(f"{api}/compare/{installed}...{revision}",
                                    params={}, deadline=deadline)
    return (isinstance(forward, dict) and type(forward.get("total_commits")) is int
            and forward["total_commits"] > 0 and isinstance(forward.get("commits"), list)
            and any(isinstance(commit, dict) and commit.get("sha") == revision
                    for commit in forward["commits"]))


def check_plugin_updates() -> dict:
    """Check supported recorded sources without installing plugins."""
    with plugin_update_guard() as acquired:
        if not acquired:
            return {"ok": False, "busy": True, "message": "A plugin operation is already running."}
        return _check_plugin_updates()


def _check_plugin_updates() -> dict:
    """Persist update status against each plugin's installed identity."""
    try:
        sources = plugin_sources(require_readable=True)
    except (OSError, ValueError):
        log.warning("Could not read the installed plugin registry during update check")
        return {"ok": False, "message": "Couldn’t read the installed plugin registry."}
    if not sources:
        return {"ok": True, "message": "No installed plugins."}
    catalogue = {}
    catalogue_complete = False
    if any(re.fullmatch(r"[a-zA-Z0-9_-]+", info["source"]) for info in sources.values()):
        try:
            catalog_sources, _ = _import()
            merged = catalog_sources.load_all(HOME)
            for sourced in merged.entries:
                entry = getattr(sourced, "entry", sourced)
                catalogue[entry.slug] = entry
            catalogue_complete = getattr(merged, "complete", True) and not getattr(merged, "stale", ())
        except Exception:
            log.warning("Could not resolve installed plugin catalogue entries")
    previous = _plugin_check_results()
    results, checks = {}, {}
    deadline = time.monotonic() + 45
    with _GITHUB_TOKEN_LOCK:
        token = _GITHUB_TOKEN or os.environ.get("ROM_HUB_GITHUB_TOKEN", "").strip() or None
    def record_failure(name, status, reason):
        results[name]["status"] = status
        log.warning("ROM Hub plugin check failed for %r: %s", name, reason)

    for name, info in sorted(sources.items()):
        identity = _plugin_identity(info)
        record = previous.get(name)
        if not isinstance(record, dict) or record.get("installed") != identity:
            record = {"installed": identity}
        results[name] = {**record, "status": "unavailable"}
        results[name].pop("offered_revision", None)
        replacement = _replacement_plugin_source(name, info["source"])
        target = _plugin_update_target({**info, "source": replacement or info["source"]}, catalogue)
        catalogue_source = re.fullmatch(r"[a-zA-Z0-9_-]+", info["source"])
        if catalogue_source:
            if target or catalogue_complete:
                results[name]["remote_source"] = target is not None
            elif _saved_remote_plugin_source(record):
                results[name]["remote_source"] = True
        if not target:
            reason = ("catalogue lookup incomplete" if catalogue_source and not catalogue_complete
                      else "no supported saved repository")
            record_failure(name, "unavailable", reason)
        elif not re.fullmatch(r"[0-9a-fA-F]{40}", info["commit"]):
            record_failure(name, "unavailable", "no valid installed Git commit")
        else:
            checks[name] = (target, info["commit"].lower(), bool(replacement))

    deadline_failure = ("unavailable", "the shared verification deadline expired")

    def error_status(error: Exception, reason: str) -> tuple[str, str]:
        if time.monotonic() >= deadline or getattr(error, "reason", None) == "deadline_exceeded":
            return deadline_failure
        return "failed", f"{reason} ({type(error.__cause__ or error).__name__})"

    def lookup(target) -> tuple[str | None, tuple[str, str] | None]:
        if time.monotonic() >= deadline:
            return None, deadline_failure
        host, repository, ref = target
        try:
            if host == "github.com":
                return _verify_plugin_revision(repository, ref, token=token, deadline=deadline), None
            return _verify_forge_plugin_revision(host, repository, ref, deadline=deadline), None
        except (OSError, ValueError) as error:
            return None, error_status(error, "repository revision lookup failed")

    def verify(check):
        target, installed, moved = check
        revision, error = revisions[target]
        if error is not None:
            status, reason = error
            return status, reason, None
        if moved and revision != installed:
            if time.monotonic() >= deadline:
                return (*deadline_failure, None)
            try:
                if not _verify_plugin_move(target, installed, revision, deadline=deadline):
                    return "failed", "the replacement history or saved ref could not be verified", None
            except (OSError, ValueError) as exc:
                return (*error_status(exc, "replacement history lookup failed"), None)
            if _bare_ref(target[2]):
                # Migration keeps the installed commit; nothing newer is offered.
                return "source_moved", None, installed
        if revision != installed:
            return "available", None, revision
        return ("source_moved" if moved else "current"), None, revision if moved else None

    if checks:
        targets = dict.fromkeys(check[0] for check in checks.values())
        github_targets = [target for target in targets if target[0] == "github.com"]
        forge_targets = [target for target in targets if target[0] != "github.com"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            # GitHub metadata uses a single nonblocking request slot. Run its
            # lookups in sequence while independent forge lookups run alongside.
            github_revisions = pool.submit(lambda: {target: lookup(target) for target in github_targets})
            # Give every source a revision lookup before spending the shared
            # deadline on ancestry for individual migrations.
            revisions = dict(zip(forge_targets, pool.map(lookup, forge_targets)))
            revisions.update(github_revisions.result())
            for name, (status, reason, offered_revision) in zip(checks, pool.map(verify, checks.values())):
                if reason:
                    record_failure(name, status, reason)
                else:
                    results[name].update(status=status, last_success=int(time.time()), last_success_status=status)
                    if offered_revision:
                        results[name]["offered_revision"] = offered_revision
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=HOME, delete=False) as handle:
            tmp = Path(handle.name)
            _json.dump(results, handle)
        os.replace(tmp, HOME / "update-checks.json")
    except OSError:
        return {"ok": False, "message": "Couldn’t save plugin check results."}
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                log.warning("Could not remove the temporary plugin check file")
    return {"ok": True, "message": "Plugin update check complete."}


def plugin_update_pending() -> bool:
    """Report whether a manual or scheduled batch is running."""
    with _plugin_batch_state_lock:
        return _plugin_batch_running


@contextmanager
def plugin_update_guard():
    """Exclude plugin writes while admitting a ROMarr update."""
    acquired = _plugin_update_lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _plugin_update_lock.release()


def repair_plugin(slug: str) -> dict:
    """Reinstall a damaged plugin from its recorded source and ref."""
    with plugin_update_guard() as acquired:
        if not acquired:
            return {"ok": False, "error": "Wait for the current plugin update to finish."}
        try:
            _, registry = _import()
            _, broken = _inspect_registry(registry)
            if not broken.get(slug, {}).get("repair_available"):
                return {"ok": False, "error": "This plugin has no damaged installation with a recorded source."}
            source = plugin_sources().get(slug)
            if not source or not source["source"]:
                return {"ok": False, "error": "This plugin has no recorded install source."}
            arguments = ["plugin", "install", source["source"]]
            if source["ref"]:
                arguments.extend(("--ref", source["ref"]))
            original_ref = source.get("original_ref")
            if original_ref:
                result = _run_cli(*arguments, verified_install=(slug, source["commit"], source["commit"]),
                                  original_ref=original_ref)
            else:
                result = _run_cli(*arguments)
            if not result["ok"]:
                raise RuntimeError("plugin reinstall failed")
            registry.Registry(HOME).get(slug)
        except Exception as exc:
            log.warning("could not repair plugin %s: %s", slug, type(exc).__name__)
            return {"ok": False, "error": "Could not reinstall the plugin from its saved source."}
    return {"ok": True}


def _saved_remote_plugin_source(check: dict) -> bool:
    """Recognize previously verified catalogue sources, including older receipts."""
    return bool(check.get("remote_source", check.get("last_success") or check.get("status") == "failed"))


def _remote_plugin_inventory():
    """Return the remote inventory and whether saved catalogue sources can be checked."""
    inventory = {}
    catalogue_check_available = False
    saved_checks = None
    for name, info in installed_plugin_details().items():
        source = info["source"]
        replacement = _replacement_plugin_source(name, source)
        if _plugin_update_target({**info, "source": replacement or source}, {}):
            inventory[name] = info
        elif re.fullmatch(r"[a-zA-Z0-9_-]+", source):
            catalogue_check_available = True
            # Legacy registrations can store a catalogue slug. Opening Update
            # must not fetch a remote catalogue just to render the inventory.
            if saved_checks is None:
                saved_checks = _plugin_check_results()
            check = saved_checks.get(name)
            if not isinstance(check, dict) or check.get("installed") != _plugin_identity(info):
                continue
            if _saved_remote_plugin_source(check):
                inventory[name] = info
    return inventory, catalogue_check_available


def plugin_update_supported() -> bool:
    """Report whether this runtime can run the plugin installer."""
    if sys.platform == "android" or not available():
        return False
    try:
        _sandbox_policy(warn=False)
    except RuntimeError:
        return False
    return True


def plugin_update_status():
    """Read inventory and receipts, reporting pending if a batch overlaps the read."""
    with _plugin_batch_state_lock:
        was_running = _plugin_batch_running
        generation = _plugin_batch_generation
    plugins, catalogue_check_available = _remote_plugin_inventory()
    with _plugin_batch_state_lock:
        pending = was_running or _plugin_batch_running or generation != _plugin_batch_generation
        return pending, _plugin_update_receipts.copy(), plugins, catalogue_check_available


def update_plugins(*, updater_reserved=None, request_id=None, verified_offers=None,
                   only_slug: str | None = None) -> dict:
    """Run one plugin batch at a time across manual and scheduled callers."""
    global _plugin_batch_running, _plugin_batch_generation
    with plugin_update_guard() as acquired:
        if not acquired:
            return {"ok": False, "busy": True, "updated": [], "failed": {},
                    "message": "Another update operation is already running"}
        if updater_reserved is not None and updater_reserved() is not False:
            return {"ok": False, "busy": True, "updated": [], "failed": {},
                    "message": "ROMarr updater status must be idle before updating plugins"}
        with _plugin_batch_state_lock:
            _plugin_batch_generation += 1
            _plugin_batch_running = True
        try:
            if verified_offers is not None:
                result = _update_plugins(verified_offers, only_slug=only_slug)
            elif only_slug:
                result = _update_plugins(only_slug=only_slug)
            else:
                result = _update_plugins()
            if request_id:
                with _plugin_batch_state_lock:
                    _plugin_update_receipts.pop(request_id, None)
                    _plugin_update_receipts[request_id] = {"request_id": request_id, "result": result}
                    if len(_plugin_update_receipts) > _PLUGIN_RECEIPT_LIMIT:
                        del _plugin_update_receipts[next(iter(_plugin_update_receipts))]
            return result
        finally:
            with _plugin_batch_state_lock:
                _plugin_batch_running = False


_TAG_REF_RE = re.compile(
    r"^(?:refs/tags/)?v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc|pre|dev)(?:[._-]?[0-9A-Za-z]+)?)?$",
    re.IGNORECASE,
)


def _semver_tag_key(value: str) -> tuple[int, int, int, int] | None:
    """Parse a strict semver release/prerelease tag; returns None for branch names like v0.4.1-maint."""
    m = _TAG_REF_RE.fullmatch(str(value or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if m.group(4) else 1)


def _norm_repo_url(url: str) -> str:
    from urllib.parse import urlsplit
    u = str(url or "").strip().rstrip("/")
    parts = urlsplit(u)
    if not parts.scheme or not parts.netloc:
        return u.removesuffix(".git")
    path = parts.path.rstrip("/").removesuffix(".git")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"


def _catalogue_update_ref(slug: str, info: dict, catalogue: dict) -> str | None:
    """When a catalog plugin was installed at an older semver tag, return the newer catalog ref.

    Returns None when the recorded ref should stay untouched (e.g. a branch
    like ``v0.4.1-maint``, a security-migrated pin with ``original_ref``, a
    custom repo outside the catalogue, or a tag already at or ahead of the
    catalogue version).
    """
    if info.get("original_ref"):
        return None
    tag_key = _semver_tag_key(str(info.get("ref") or ""))
    if tag_key is None:
        return None
    entry = catalogue.get(slug)
    if entry is None:
        return None
    source = str(info.get("source") or "").strip()
    entry_install = str(getattr(entry, "install", "") or "").strip()
    if source != slug and (not entry_install or _norm_repo_url(source) != _norm_repo_url(entry_install)):
        return None
    cat_key = _semver_tag_key(str(getattr(entry, "version", "") or ""))
    if cat_key is None or cat_key <= tag_key:
        return None
    return str(getattr(entry, "ref", "") or "").strip()


def _update_plugins(verified_offers=None, *, only_slug: str | None = None) -> dict:
    """Update all recorded sources or only explicitly requested verified offers.

    A plugin pinned to a ref updates within that ref (a branch moves, a tag
    does not). A migration pins an ambiguous (bare) ref to the installed
    commit, keeps the old name as `original_ref`, and reports it in `pinned`. A plugin
    installed from a catalog slug updates when its catalog does. Uses the
    Hub's own install path, so staging, state.json
    and the manifest check are the Hub's -- nothing here reaches around them.
    Reports changed commits separately from successful reinstalls. One
    plugin failing never stops the rest.
    """
    sources = plugin_sources()
    if only_slug:
        if only_slug not in sources:
            return {"ok": False, "updated": [], "failed": {only_slug: "plugin is not installed"},
                    "message": f"plugin {only_slug!r} is not installed"}
        sources = {only_slug: sources[only_slug]}
    offered_revisions = {}
    if verified_offers is not None:
        checks = _plugin_check_results()
        selected = {}
        stale = {}
        for name, displayed_revision in verified_offers.items():
            info, check = sources.get(name), checks.get(name)
            revision = check.get("offered_revision") if isinstance(check, dict) else None
            if (info and isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision)
                    and revision == displayed_revision and check.get("installed") == _plugin_identity(info)
                    and check.get("status") in ("available", "source_moved")
                    and check.get("last_success_status") == check["status"] and check.get("last_success")):
                offered_revisions[name] = revision
                selected[name] = info
            else:
                stale[name] = "The verified update offer changed. Check again."
        if stale:
            return {"ok": False, "offer_rejected": True, "updated": [], "failed": stale,
                    "message": "The verified update offers changed. Check again."}
        sources = selected
    if not sources:
        return {"ok": True, "updated": [], "failed": {},
                "message": "no installed plugins"}
    updated, unchanged, unverified, failed = [], [], [], {}
    migrated, pinned = {}, {}
    catalogue = {}
    if any(
        not info.get("original_ref")
        and slug not in offered_revisions
        and _semver_tag_key(str(info.get("ref") or "")) is not None
        for slug, info in sources.items()
    ):
        try:
            catalog_sources, _ = _import()
            merged = catalog_sources.load_all(HOME)
            for sourced in merged.entries:
                entry = getattr(sourced, "entry", sourced)
                catalogue[entry.slug] = entry
        except Exception:
            log.warning("Could not resolve catalogue entries while checking tagged plugin updates")
    for slug, info in sorted(sources.items()):
        if not info["source"]:
            failed[slug] = "no recorded source -- installed by hand?"
            continue
        replacement = _replacement_plugin_source(slug, info["source"])
        if replacement:
            target = _plugin_update_target({**info, "source": replacement}, {})
            deadline = time.monotonic() + 45
            try:
                revision = _verify_forge_plugin_revision(*target, deadline=deadline)
                verified = _verify_plugin_move(target, info["commit"].lower(), revision, deadline=deadline)
            except (OSError, ValueError):
                verified = False
            if not verified:
                failed[slug] = "Could not verify the saved plugin ref at its new source."
                continue
        ref = info["ref"]
        original_ref = info.get("original_ref")
        pin_note = ""
        if not replacement and slug not in offered_revisions:
            cat_ref = _catalogue_update_ref(slug, info, catalogue)
            if cat_ref is not None:
                ref = cat_ref
        if replacement and _bare_ref(ref):
            # A bare name could have been a tag on the retired repository, so
            # it never advances: the plugin moves at the commit it runs today.
            original_ref, ref = ref, info["commit"].lower()
            revision = ref
            # Reported only once the install and the inventory check succeed.
            pin_note = (f"now pinned to {ref[:12]} instead of following "
                        f"'{original_ref}'; reinstall it from the catalogue to follow a branch")
        offered_revision = offered_revisions.get(slug)
        if offered_revision and (replacement or original_ref):
            expected = revision if replacement else info["commit"]
            if offered_revision != expected:
                failed[slug] = "The checked plugin revision changed. Check again."
                continue
        args = ["plugin", "install", replacement or info["source"]]
        if ref:
            args += ["--ref", ref]
        if original_ref:
            expected = revision if replacement else info["commit"]
            result = _run_cli(*args, verified_install=(slug, expected, info["commit"].lower()),
                              original_ref=original_ref)
        elif replacement:
            result = _run_cli(*args, verified_install=(slug, revision, info["commit"].lower()))
        elif offered_revision:
            # Verify the staged commit without imposing migration-only ancestry rules.
            result = _run_cli(*args, verified_install=(slug, offered_revision, offered_revision))
        else:
            result = _run_cli(*args)
        if not result["ok"]:
            failed[slug] = (result["err"] or result["out"] or
                            "install failed")[:200]
            continue
        installed = plugin_sources().get(slug, {})
        if replacement and (installed.get("source") != replacement or installed.get("ref") != ref
                            or installed.get("commit", "").lower() != revision
                            or installed.get("original_ref") != original_ref):
            unverified.append(slug)
            continue
        before = info["commit"].lower()
        after = installed.get("commit", "").lower()
        if not all(re.fullmatch(r"[0-9a-f]{40}", revision) for revision in (before, after)):
            unverified.append(slug)
            continue
        if replacement:
            migrated[slug] = installed
            if pin_note:
                pinned[slug] = pin_note
        if before == after:
            unchanged.append(slug)
        else:
            updated.append(slug)
    if updated or failed or migrated:
        message = f"Updated {len(updated)}, failed {len(failed)}."
        if migrated:
            message += f" Migrated {len(migrated)} plugin source(s)."
        if pinned:
            message += (f" {len(pinned)} now track a fixed commit instead of a branch name: "
                        + ", ".join(sorted(pinned)) + ".")
    elif not unverified:
        message = "No plugin updates found."
    else:
        message = "Plugin refresh completed."
    if unverified:
        message += f" Could not verify revision changes for {len(unverified)} plugin(s)."
    result = {"ok": not failed, "updated": updated, "unchanged": unchanged,
              "unverified": unverified, "failed": failed, "message": message}
    if migrated:
        result["migrated"] = migrated
    if pinned:
        result["pinned"] = pinned
    return result


# ------------------------------------------------------------- search/fetch --
#
# The two in-process bridges the acquisition pipeline needs: `search` asks
# every enabled plugin that declares the capability, and `fetch` downloads one
# chosen result into a staging directory through the plugin's own gated plan.
# Both go through the Hub's own machinery -- PluginProcess, FetchPlan
# allowlisting, HttpDownloader -- so the confinement and network policy a
# plugin runs under are the Hub's, not a copy of them here.

import base64
import json as _json

HUB_SCHEME = "hub://"


def encode_result(row: dict) -> str:
    """A search result as a grabbable URL.

    The download pipeline speaks URLs: `Release.download_url` is what
    `hand_off` gives a client. A hub result is not a URL -- it is a
    (plugin, source_id) pair the plugin can turn back into a FetchPlan -- so
    the whole row rides along, base64-encoded. Opaque by design: nothing
    downstream parses it except `fetch`, and a credential-free encoding keeps
    it safe to store in the ledger and the queue.
    """
    payload = base64.urlsafe_b64encode(
        _json.dumps(row, sort_keys=True).encode("utf-8")).decode("ascii")
    return HUB_SCHEME + payload


def decode_result(url: str) -> dict:
    """The search result inside a `hub://` URL. Raises ValueError if it is
    not one or does not decode -- a corrupt ledger row must fail loudly, not
    silently fetch nothing."""
    if not str(url or "").startswith(HUB_SCHEME):
        raise ValueError("not a hub:// URL")
    try:
        raw = base64.urlsafe_b64decode(
            url[len(HUB_SCHEME):].encode("ascii"))
        row = _json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"undecodable hub URL: {exc}") from exc
    if not isinstance(row, dict) or not row.get("source_id"):
        raise ValueError("hub URL carries no source_id")
    return row


def _unsandboxed() -> bool:
    """Apply explicit policy and trusted startup before the Hub launches workers."""
    allow = _sandbox_policy()
    from .plugin_safety import install_trusted_startup
    install_trusted_startup()
    return allow


def archive_org_auth_status() -> dict:
    """Expose configuration status, never credentials, to ROMarr's UI."""
    try:
        from .ia_auth import status
    except ImportError:
        return {"configured": False, "external": False,
                "error": "Install the pinned ROM Hub version for Archive.org authentication"}
    return status(HOME)


def archive_org_auth_configure(email="", password="", clear=False) -> dict:
    """UI operation: store in ROM Hub's secret store, NOT in plugin config."""
    if not clear:
        try:
            from rom_hub.registry import Registry
            Registry(HOME).get("archive-org")
        except (ImportError, LookupError, OSError, ValueError):
            return {"ok": False, "error": "Install the Archive.org plugin first"}
    try:
        from .ia_auth import configure
    except ImportError:
        return {"ok": False,
                "error": "Install the pinned ROM Hub version for Archive.org authentication"}
    return configure(HOME, email=email, password=password, clear=clear)


#: Search sources that hand game downloads to the operator's browser.
BROWSER_ONLY_SEARCH_PLUGINS = frozenset({"theromdepot"})

#: Plugins whose search results are not game files: guides, video
#: tutorials, manuals, mods, artwork, cheats, save tools, BIOS and emulator
#: listings, and source repositories. Their rows are useful on their own
#: pages but are never a release for a game request -- a "Super Metroid
#: review" video must not be grabbed and imported as Super Metroid.
NON_GAME_PLUGINS = frozenset({
    "youtube-tutorials", "strategywiki", "gamefaqs", "game-manuals",
    "moddb", "gamebanana", "nexusmods", "modrinth", "curseforge", "thunderstore",
    "github-games", "ludusavi", "retroarch-autoconfig", "libretro-cheats",
    "libretro-thumbnails", "libretro-overlays", "libretro-database", "openvgdb",
    "hasheous", "open-bios", "emulators", "libretro-cores", "retroachievements",
    "compressatorium", "mdm",
})

#: Plugins whose catalogue only covers specific platforms. When an operator
#: searches for a specific system outside a plugin's scope (e.g. searching for
#: a Switch or SNES game while `demozoo`, `aminet` or `worldofspectrum` is
#: enabled), skipping incompatible plugins avoids waiting on slow remote APIs
#: whose results could never match the requested platform.
PLATFORM_SCOPED_PLUGINS: dict[str, frozenset[str]] = {
    "demozoo": frozenset({
        "dos", "amiga", "c64", "zxs", "zx81", "sinclair-zx81", "atari-st",
        "cpc", "msx", "msx2", "vic-20", "plus4", "atari800", "atari2600",
        "apple2", "appleii", "win", "linux",
    }),
    "aminet": frozenset({"amiga", "cd32"}),
    "whdload": frozenset({"amiga", "cd32"}),
    "lemon64": frozenset({"c64"}),
    "csdb": frozenset({"c64", "vic-20", "plus4"}),
    "worldofspectrum": frozenset({"zxs", "zx81", "sinclair-zx81"}),
    "zxart": frozenset({"zxs", "zx81", "sinclair-zx81"}),
    "famicom-world": frozenset({"nes", "fds"}),
    "snes-central": frozenset({"snes"}),
    "smwcentral": frozenset({"snes", "n64"}),
    "exodos": frozenset({"dos", "win"}),
    "repacks": frozenset({"win", "pc", "windows", "dos", "linux"}),
    "scummvm-freeware": frozenset({"dos", "win", "amiga", "atari-st", "mac"}),
}


def _plugin_supports_platform(plugin, platform: str | None) -> bool:
    """Whether `plugin` can return game releases for `platform` when `only` is None."""
    slug = str(getattr(plugin, "slug", "") or "")
    if slug in NON_GAME_PLUGINS:
        return False
    if not platform:
        return True
    resolved = resolve(platform)
    candidates = {str(platform).lower(), str(_search_platform(platform) or "").lower()}
    if resolved is not None:
        candidates.add(resolved.slug.lower())
    candidates.discard("")
    scoped = PLATFORM_SCOPED_PLUGINS.get(slug)
    if scoped is not None and not (candidates & scoped):
        return False
    manifest_plats = getattr(getattr(plugin, "manifest", None), "platforms", None) or ()
    if manifest_plats:
        declared = {str(p).strip().lower() for p in manifest_plats if str(p).strip()}
        if declared and not (declared & {"*", "all", "any"}) and not (candidates & declared):
            return False
    return True


def has_download_plugin() -> bool:
    """Check installed manifests for enabled ROM Hub acquisition or downloader plugins."""
    try:
        _, registry = _import()
        healthy, _ = _inspect_registry(registry)
        from .downloader_plugins import DOWNLOADER_PLUGIN_SLUGS
        downloader_slugs = frozenset(DOWNLOADER_PLUGIN_SLUGS)
        return any(
            getattr(plugin, "enabled", False) is True
            and (
                getattr(plugin, "slug", "") in downloader_slugs
                or bool({"importer", "torrent"} & plugin.manifest.capabilities.keys())
            )
            for plugin in healthy.values()
        )
    except Exception:
        return False


def searchable_plugins() -> list[str]:
    """Slugs of installed, enabled plugins that declare `search`."""
    try:
        _, registry = _import()
        healthy, _ = _inspect_registry(registry)
        return sorted(p.slug for p in healthy.values()
                      if getattr(p, "enabled", True)
                      and "search" in (getattr(p.manifest, "capabilities", ())
                                       or ()))
    except Exception:
        return []


def _search_platform(platform: str | None) -> str | None:
    """Translate ROMarr IDs/labels to the shared ROM Hub source vocabulary.

    Archive.org, No-Intro and other Hub sources use RomM identifiers for
    these machines. Keep this conversion at the plugin boundary: persisted
    ROMarr IDs and collection-path filtering must retain their own identity.
    Unknown plugin-specific IDs pass through without broadening the search.
    """
    resolved = resolve(platform) if platform else None
    slug = resolved.slug if resolved else platform
    return {
        "genesis-slash-megadrive": "genesis",
        "turbografx16--1": "tg16",
        "odyssey-2-slash-videopac-g7000": "odyssey-2",
        "sinclair-zx81": "zx81",
        "apple2": "appleii",
    }.get(slug, slug)


def sync_plugin(plugin, on_progress):
    """Run a declared sync with the same network and confinement policies as search."""
    from rom_hub.broker.fetcher import HttpxFetcher
    from rom_hub.cli import prepare_assets
    from rom_hub.dispatcher import sync_plugin as dispatch_sync

    timeout = 180
    fetcher = _build_fetcher(HttpxFetcher, timeout=timeout)
    try:
        return dispatch_sync(plugin, fetcher, timeout=timeout, allow_unsandboxed=_unsandboxed(),
                             secrets=_plugin_secrets(plugin), data_assets=prepare_assets(plugin, HOME),
                             on_progress=on_progress)
    finally:
        fetcher.close()


def search(query: str, platform: str | None = None, limit: int = 25,
           timeout: float = 90.0, only: str | tuple[str, ...] | None = None) -> tuple[list[dict], str]:
    """Search every enabled ROM Hub plugin, merged.

    Returns `(rows, error)`. Rows are plain dicts with the Hub's SearchResult
    fields (source_id, title, platform, size_bytes, url, plugin). `only`
    limits the fan-out to those plugin slugs (one plugin's own search box).
    `error` is
    a string when the Hub itself could not be used at all; a single plugin
    failing is not an error -- the Hub's fan-out already isolates those, and
    "two of three sources answered" is a normal search, not a fault.
    """
    try:
        from rom_hub import registry as _registry
        from rom_hub.broker.fetcher import HttpxFetcher
        from rom_hub.dispatcher import search_all
    except Exception as exc:
        return [], f"ROM Hub is not installed: {exc}"
    try:
        healthy, _ = _inspect_registry(_registry)
        plugins = [p for p in healthy.values()
                   if getattr(p, "enabled", True)
                   and (only is None or (p.slug == only if isinstance(only, str) else p.slug in only))
                   and (only is not None or _plugin_supports_platform(p, platform))
                   and "search" in (getattr(p.manifest, "capabilities", ())
                                    or ())]
    except Exception as exc:
        return [], f"could not read the plugin registry: {exc}"
    if not plugins:
        return [], ""
    # The fetcher gets the same budget as the call. Its own default (30s) is
    # shorter than some sources need -- MiNERVA measured 21-25s per query
    # live, and a ReadTimeout inside the plugin surfaced as a plugin failure
    # rather than as a slow source. One timeout to reason about, not two.
    try:
        from .ia_session import archive_transport
        from .ia_auth import status as ia_status
    except ImportError:
        ia = {"configured": False, "external": False, "error": ""}
        archive_transport = lambda *a, **k: None
    else:
        ia = ia_status(HOME)
    # ROM Hub shares a fetcher across all plugins in a search fanout.
    # Split only when IA auth is configured, so another plugin cannot use
    # the Archive.org cookies through an otherwise allowed archive.org URL.
    auth_error = ""
    if ia["error"]:
        # Never silently downgrade a configured but invalid account to
        # anonymous access. Other plugins should still return their results.
        auth_error = "Archive.org authentication: " + ia["error"]
        plugins = [p for p in plugins if p.slug != "archive-org"]
    if ia["configured"]:
        batches = [
            ([p for p in plugins if p.slug != "archive-org"], None),
            ([p for p in plugins if p.slug == "archive-org"], "archive-org"),
        ]
    else:
        batches = [(plugins, None)]
    call_limit = 100 if platform else limit
    active_batches = [(group, auth_slug) for group, auth_slug in batches if group]

    def _run_batch(group, auth_slug) -> tuple[list[dict], str]:
        batch_rows: list[dict] = []
        batch_err = ""
        try:
            transport = archive_transport(auth_slug, HOME) if auth_slug else None
            fetcher = _build_fetcher(HttpxFetcher, timeout=max(60.0, timeout), transport=transport)
        except Exception as exc:
            return [], f"Archive.org authentication setup failed: {type(exc).__name__}: {exc}"
        try:
            outcome = search_all(group, fetcher=fetcher, query=query,
                                 secrets_for=_plugin_secrets,
                                 platform=_search_platform(platform), limit=call_limit, timeout=timeout,
                                 allow_unsandboxed=_unsandboxed())
        except Exception as exc:
            return [], f"ROM Hub search failed: {type(exc).__name__}: {exc}"
        finally:
            fetcher.close()
        for source in getattr(outcome, "statuses", []):
            if source.slug == "archive-org" and not source.ok:
                batch_err = f"Archive.org search failed: {source.error}"
            elif only is not None and source.slug == only and not source.ok:
                # Asked about one plugin, its failure is the answer -- not
                # an empty result list that reads as "the site has nothing".
                batch_err = f"{only} search failed: {source.error}"
        for r in outcome.results:
            try:
                batch_rows.append(r.model_dump())
            except Exception:  # pragma: no cover -- pydantic model, always dumps
                batch_rows.append(dict(r))
        return batch_rows, batch_err

    inprocess_only = False
    try:
        from rom_hub.broker import inprocess as _inprocess
        inprocess_only = bool(_inprocess.required())
    except Exception:
        inprocess_only = False

    rows: list[dict] = []
    if len(active_batches) > 1 and not inprocess_only:
        # Run Archive.org authenticated batch concurrently with non-Archive plugins
        # on subprocess runtimes while keeping each batch's fetcher and transport
        # strictly isolated. In-process runtimes serialize app-wide on one lock,
        # so running sequentially avoids wasting watchdog budget in the queue.
        with ThreadPoolExecutor(max_workers=len(active_batches)) as pool:
            futs = [pool.submit(_run_batch, group, auth_slug) for group, auth_slug in active_batches]
            for fut in futs:
                b_rows, b_err = fut.result()
                rows.extend(b_rows)
                if b_err:
                    auth_error = b_err
    else:
        for group, auth_slug in active_batches:
            b_rows, b_err = _run_batch(group, auth_slug)
            rows.extend(b_rows)
            if b_err:
                auth_error = b_err
    resolved_plat = resolve(platform) if platform else None

    # Group by plugin to cap at limit and filter collection paths (#118)
    _VENDOR_DIRS = frozenset({"nintendo", "sony", "sega", "atari", "nec", "snk", "bandai", "microsoft"})
    _NON_GAME_QUALIFIERS = frozenset({"umd video", "umd music"})

    def _resolve_folder_machine(folder_parts: list[str]):
        """Resolve a No-Intro/Redump/TOSEC/RA/T-En folder hierarchy to a Platform."""
        for idx in range(len(folder_parts) - 1, -1, -1):
            folder = folder_parts[idx]
            low = folder.lower()
            if low in _VENDOR_DIRS:
                continue
            if any(f"({tag})" in low or f"[{tag}]" in low for tag in _NON_GAME_QUALIFIERS):
                return None
            direct = resolve(folder)
            if direct is not None:
                return direct
            # Strip parenthetical/bracketed qualifiers like "(Decrypted)", "(BigEndian)",
            # "[T-En] Collection", "[zstd-19-128k]" in O(N) without regex backtracking.
            out_chars: list[str] = []
            depth_p = depth_b = 0
            for ch in folder:
                if ch == "(":
                    depth_p += 1
                elif ch == ")" and depth_p > 0:
                    depth_p -= 1
                elif ch == "[":
                    depth_b += 1
                elif ch == "]" and depth_b > 0:
                    depth_b -= 1
                elif depth_p == 0 and depth_b == 0:
                    out_chars.append(ch)
            cleaned = " ".join("".join(out_chars).split())
            if cleaned.lower().endswith(" collection"):
                cleaned = cleaned[:-len(" collection")].rstrip()
            candidates: list[str] = []
            if cleaned and cleaned != folder:
                candidates.append(cleaned)
            hyphen_pieces = [part.strip() for part in cleaned.split(" - ") if part.strip()]
            if len(hyphen_pieces) > 1:
                candidates.extend(hyphen_pieces)
                if hyphen_pieces[0].lower() in _VENDOR_DIRS:
                    candidates.append(f"{hyphen_pieces[0]} {hyphen_pieces[1]}")
            for chunk in ([cleaned] + hyphen_pieces):
                if " & " in chunk:
                    candidates.extend(p.strip() for p in chunk.split(" & ") if p.strip())
            # Pair TOSEC vendor/system folders like `Nintendo/64` -> `Nintendo 64`.
            if idx > 0 and folder_parts[idx - 1].lower() in _VENDOR_DIRS:
                candidates.append(f"{folder_parts[idx - 1]} {cleaned or folder}")
            for cand in candidates:
                if cand.lower() in _VENDOR_DIRS:
                    continue
                hit = resolve(cand)
                if hit is not None:
                    return hit
        return None

    by_plugin: dict[str, list[dict]] = {}
    for row in rows:
        plugin_slug = str(row.get("plugin") or "")
        extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        coll_path = extra.get("path")
        if resolved_plat and coll_path:
            parts = [p.strip() for p in re.split(r"[\/]+", str(coll_path)) if p.strip() and p != "."]
            folder_parts = parts[:-1] if len(parts) > 1 else parts
            found_machine = _resolve_folder_machine(folder_parts)
            if found_machine is not None:
                if not same_machine(found_machine.slug, resolved_plat.slug):
                    continue  # names another machine -> drop
            else:
                row_plat_raw = str(row.get("platform") or "").strip()
                row_plat = resolve(row_plat_raw) if row_plat_raw else None
                if row_plat is not None:
                    if not same_machine(row_plat.slug, resolved_plat.slug):
                        continue
                else:
                    title = str(row.get("title") or "").lower()
                    has_ext = any(title.endswith(ext) for ext in resolved_plat.extensions)
                    if not has_ext:
                        continue  # names no machine and title has no platform extension -> drop

        by_plugin.setdefault(plugin_slug, []).append(row)

    rows = []
    for plugin_slug, p_rows in by_plugin.items():
        # A plugin that could only match titles (see `platform_evidence`) mixes
        # other machines' copies in, so what it sent is all judged.
        judged_later = any((row.get("extra") or {}).get("requested_platform") for row in p_rows)
        rows.extend(p_rows[:call_limit if judged_later else limit])
    return rows, auth_error


def resolve_torrents(rows: list[dict]) -> list[dict]:
    """Resolve plugin torrent rows through the plugin's validated capability.

    Rows are grouped by plugin so one sandboxed subprocess handles a batch.
    Legacy plugins whose source id is itself a magnet keep their DHT-only
    fallback if resolution fails. Collection rows keep the magnet in extra
    metadata and fail closed when the plugin cannot validate it, so an
    unapproved magnet never reaches qBittorrent.
    """
    if not rows:
        return rows
    try:
        from rom_hub import registry as _registry
        from rom_hub.broker.fetcher import HttpxFetcher
        from rom_hub.broker.host import PluginProcess
        from rom_hub.types import SearchResult
    except Exception as exc:
        log.warning("torrent resolution unavailable: %s", exc)
        return rows

    def raw_magnet(row: dict) -> str:
        source_id = str(row.get("source_id") or "")
        if source_id.startswith("magnet:"):
            return source_id
        extra = row.get("extra")
        return (str(extra.get("torrent_magnet") or "")
                if isinstance(extra, dict) else "")

    by_plugin: dict[str, list[dict]] = {}
    for row in rows:
        if raw_magnet(row).startswith("magnet:"):
            by_plugin.setdefault(str(row.get("plugin") or ""), []).append(row)
    if not by_plugin:
        return rows

    fetcher = HttpxFetcher(timeout=90.0)
    try:
        for slug, plugin_rows in by_plugin.items():
            try:
                plugin = _registry.Registry(HOME).get(slug)
            except Exception as exc:
                log.warning("cannot resolve torrents for %r: %s", slug, exc)
                continue
            if not getattr(plugin, "enabled", True):
                continue
            manifest = getattr(plugin, "manifest", None)
            if "torrent" not in (getattr(manifest, "capabilities", None) or {}):
                # No torrent capability: these rows stay on the hub:// lane.
                continue
            try:
                with PluginProcess(
                        plugin_dir=plugin.path, manifest=manifest,
                        config=getattr(plugin, "config", {}) or {},
                        fetcher=fetcher, timeout=90.0,
                        secrets=_plugin_secrets(plugin),
                        allow_unsandboxed=_unsandboxed()) as proc:
                    for row in plugin_rows:
                        raw = raw_magnet(row)
                        try:
                            result = SearchResult(**{
                                k: v for k, v in row.items() if k != "magnet"})
                            source = proc.resolve_torrent(result)
                            magnet = str(getattr(source, "source", "") or "")
                            # Only a magnet kind belongs here; a torrent_url
                            # would need the fetch lane, not the client.
                            if (magnet.startswith("magnet:")
                                    and getattr(source, "kind", "") == "magnet"):
                                row["magnet"] = magnet
                        except Exception as exc:
                            log.warning(
                                "%s could not resolve its torrent for %r: %s",
                                slug, row.get("title", "")[:60], exc)
                            # Old plugins use the source_id itself as a bare
                            # magnet. New collection rows keep the magnet in
                            # extra and must not bypass the host's allowlist.
                            if str(row.get("source_id") or "").startswith("magnet:"):
                                row.setdefault("magnet", raw)
            except Exception as exc:
                log.warning("torrent plugin %r failed to run: %s", slug, exc)
                for row in plugin_rows:
                    source_id = str(row.get("source_id") or "")
                    if source_id.startswith("magnet:"):
                        row.setdefault("magnet", source_id)
    finally:
        fetcher.close()
    return rows


def manual_pdf_link(identifier: str, platform: str) -> str:
    """Ask the Game Manuals plugin for its vetted PDF links without downloading."""
    from .game_manuals import archive_pdf_url, archive_url

    source_url = archive_url(identifier)
    try:
        from rom_hub import registry
        from rom_hub.broker.fetcher import HttpxFetcher
        from rom_hub.broker.host import PluginProcess
        from rom_hub.types import SearchResult
        plugin = registry.Registry(HOME).get("game-manuals")
        if not getattr(plugin, "enabled", True):
            return ""
        fetcher = _build_fetcher(HttpxFetcher, timeout=12)
        try:
            with PluginProcess(plugin_dir=plugin.path, manifest=plugin.manifest,
                               config=getattr(plugin, "config", {}) or {},
                               fetcher=fetcher, timeout=12, secrets=_plugin_secrets(plugin),
                               allow_unsandboxed=_unsandboxed()) as proc:
                plan = proc.plan(SearchResult(source_id=identifier, title=identifier,
                                               platform=_search_platform(platform) or "manuals",
                                               url=source_url, plugin="game-manuals"))
            for entry in plan.files[:32]:
                try:
                    return archive_pdf_url(identifier, str(entry.url))
                except ValueError:
                    continue
        finally:
            fetcher.close()
    except Exception as exc:  # noqa: BLE001 - keep the Archive reader available
        log.info("Game Manuals PDF plan unavailable: %s", type(exc).__name__)
    return ""


def _plan_folder(result) -> str:
    """A folder name of its own for one result's files."""
    import hashlib
    source = str(getattr(result, "source_id", "") or "")
    title = re.sub(r"[^\w ()\[\]-]+", " ", str(getattr(result, "title", "") or ""))
    name = " ".join(title.split())[:80].strip() or "download"
    return f"{name} {hashlib.sha256(source.encode('utf-8')).hexdigest()[:8]}"


def fetch(row: dict, dest_dir) -> dict:
    """Download one search result into `dest_dir` through its plugin.

    The plugin is asked for a FetchPlan -- the Hub re-validates the shape and
    allowlists every URL against the manifest's declared hosts -- and the
    Hub's own downloader streams the files. This is the download half of the
    Hub's `import`; the upload half deliberately does not run here, because
    ROMarr's import pipeline (DAT verification, naming, history, blocklist)
    owns what happens to a finished file.
    """
    from pathlib import Path
    try:
        from rom_hub import registry as _registry
        from rom_hub.broker.fetcher import HttpxFetcher
        from rom_hub.broker.host import PluginProcess
        from rom_hub.importer import HttpDownloader
        from rom_hub.types import SearchResult
    except Exception as exc:
        return {"ok": False, "error": f"ROM Hub is not installed: {exc}",
                "files": []}
    slug = str(row.get("plugin") or "")
    try:
        result = SearchResult(**row)
    except Exception as exc:
        return {"ok": False, "error": f"invalid hub result: {exc}", "files": []}
    try:
        plugin = _registry.Registry(HOME).get(slug)
    except Exception as exc:
        return {"ok": False,
                "error": f"plugin {slug!r} is not installed: {exc}",
                "files": []}
    if not getattr(plugin, "enabled", True):
        return {"ok": False,
                "error": f"plugin {slug!r} is disabled", "files": []}
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        from .ia_session import archive_transport
    except ImportError:
        archive_transport = lambda *a, **k: None
    try:
        fetcher = _build_fetcher(HttpxFetcher, transport=archive_transport(slug, HOME))
    except Exception as exc:
        return {"ok": False,
                "error": f"Archive.org authentication setup failed: {type(exc).__name__}: {exc}",
                "files": []}
    try:
        dl_transport = _wrap_download_transport(archive_transport(slug, HOME))
        with PluginProcess(plugin_dir=plugin.path, manifest=plugin.manifest,
                           config=getattr(plugin, "config", {}) or {},
                           fetcher=fetcher,
                           secrets=_plugin_secrets(plugin),
                           allow_unsandboxed=_unsandboxed()) as proc:
            plan = proc.plan(result)
            allowlist = getattr(proc, "network_policy",
                                list(getattr(plugin.manifest, "network", []) or []))
            cookie_hosts = list(getattr(plugin.manifest, "network", []) or [])
            session_cookie = str((_plugin_secrets(plugin) or {}).get("session_cookie") or "").strip()
            if session_cookie and cookie_hosts:
                dl_transport = _wrap_plugin_cookie_transport(dl_transport, session_cookie, cookie_hosts)
            plan_platform = str(getattr(plan, "platform", "") or getattr(result, "platform", "") or "")
            allows_inst = payload_guard.allows_installers_for(slug, plan_platform)
            if len(plan.files) > 1 and not any(getattr(f, "subdir", None) for f in plan.files):
                # Several files are reported to the importer as their folder,
                # which must not be the one every other download shares.
                dest /= _plan_folder(result)
                dest.mkdir(parents=True, exist_ok=True)
            with HttpDownloader(allowlist=allowlist, transport=dl_transport) as downloader:
                files = []
                for f in plan.files:
                    pre_block = payload_guard.check_delivery_target(
                        getattr(f, "url", ""),
                        getattr(f, "filename", ""),
                        plan_platform,
                        allows_installers=allows_inst,
                        source=f"hub:{slug}",
                    )
                    if pre_block:
                        raise RuntimeError(pre_block)
                    dl_kwargs = {"headers": f.headers} if getattr(f, "headers", None) else {}
                    saved = download_resuming(downloader, f.url,
                                              dest / f.relative_path(),
                                              f.size_bytes,
                                              **dl_kwargs)
                    payload_guard.inspect_downloaded_file(
                        Path(saved),
                        plan_platform,
                        allows_installers=allows_inst,
                        source=f"hub:{slug}",
                    )
                    files.append(str(saved))
    except Exception as exc:
        return {"ok": False,
                "error": f"{type(exc).__name__}: {exc}", "files": []}
    finally:
        fetcher.close()
    return {"ok": True, "error": "", "files": files}


#: Seconds to wait before each resume of a download the server cut off. Five
#: resumes ride out a flaky mirror; a source that keeps dropping after them
#: fails the job, and its partial file stays, so the next grab of the same
#: release resumes from it.
RESUME_WAITS = (5, 15, 30, 60, 120)


class DroppedDownload(RuntimeError):
    """A download the server kept cutting off, after every resume."""


def _broke_off(exc: BaseException) -> bool:
    """Whether a download failed in transit (a dropped or timed-out connection), not by refusal.

    rom_hub's downloader wraps httpx's error in its DownloadError; a
    TransportError underneath is the connection, which a Range request can
    resume. An HTTP status, a host outside the allowlist, or a blocked
    payload is an answer, and asking again gets the same one.
    """
    try:
        import httpx
    except ImportError:  # pragma: no cover -- rom_hub depends on httpx
        return False
    return isinstance(exc.__cause__, httpx.TransportError)


def download_resuming(downloader, url: str, dest: Path, size: int | None = None, *,
                      sleep=time.sleep, **kwargs):
    """`downloader.download`, resumed from the bytes on disk whenever the connection drops.

    rom_hub's HttpDownloader resumes a partial file with a Range request when
    it is asked for the same destination again, so a connection the server
    closes halfway (archive.org does, hours into a large file) costs only the
    wait, not the download. A file shorter than the plan's size after a clean
    end is resumed the same way. After `RESUME_WAITS` runs out the download
    fails as DroppedDownload, saying how far it got.
    """
    dest = Path(dest)
    drops = 0
    while True:
        try:
            saved = downloader.download(url, dest, size, **kwargs)
        except Exception as exc:
            if not _broke_off(exc):
                raise
            # Its type only: the message quotes the URL, and a plugin's link
            # may carry a token.
            last = type(exc.__cause__ or exc).__name__
        else:
            have = Path(saved).stat().st_size if Path(saved).exists() else 0
            if not size or have >= size:
                return saved
            last = f"the server ended the file at {have} of {size} bytes"
        if drops >= len(RESUME_WAITS):
            have = dest.stat().st_size if dest.exists() else 0
            host = urlparse(url).hostname or "the server"
            of = f" of {size}" if size else ""
            raise DroppedDownload(
                f"{host} dropped the connection {drops + 1} times; {have}{of} bytes are "
                f"kept and a later attempt resumes from them ({last})") from None
        log.warning("download of %s broke off (%s); resuming in %ss",
                    dest.name, last, RESUME_WAITS[drops])
        sleep(RESUME_WAITS[drops])
        drops += 1



_PC_PLATFORMS = payload_guard.INSTALLER_CAPABLE_PLATFORMS
_BLOCKED_CONSOLE_EXEC_EXTS = payload_guard.BLOCKED_EXECUTABLE_EXTENSIONS
_MALWARE_ADVISORY_URL = payload_guard.MALWARE_ADVISORY_URL


def _is_blocked_exec_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    return any(low.endswith(ext) for ext in _BLOCKED_CONSOLE_EXEC_EXTS)


def _check_safe_plugin_download(saved_path: Path, platform: str, *,
                                allows_installers: bool | None = None,
                                source: str = "hub") -> None:
    """Reject and delete unexpected executables/disguised binaries inside downloads."""
    allow = (str(platform or "").strip().lower() in _PC_PLATFORMS) if allows_installers is None else bool(allows_installers)
    payload_guard.inspect_downloaded_file(
        Path(saved_path),
        platform,
        allows_installers=allow,
        source=source,
    )


def resolve_delivery_urls(row: dict) -> dict:
    """Resolve safe direct/browser URLs for a plugin search row without downloading."""
    slug = str(row.get("plugin") or "").strip()
    if not slug:
        return {"ok": False, "error": "plugin slug is required", "urls": [], "browser_url": ""}
    try:
        from rom_hub import registry as _registry
        from rom_hub.broker.fetcher import HttpxFetcher
        from rom_hub.broker.host import PluginProcess
        from rom_hub.types import SearchResult
    except Exception as exc:
        return {"ok": False, "error": f"ROM Hub is not installed: {exc}", "urls": [], "browser_url": ""}
    try:
        plugin = _registry.Registry(HOME).get(slug)
    except Exception as exc:
        return {"ok": False, "error": f"plugin {slug!r} is not installed: {exc}", "urls": [], "browser_url": ""}
    if not getattr(plugin, "enabled", True):
        return {"ok": False, "error": f"plugin {slug!r} is disabled", "urls": [], "browser_url": ""}
    allowlist = list(getattr(plugin.manifest, "network", []) or [])
    caps = set(getattr(plugin.manifest, "capabilities", None) or {})
    urls: list[dict] = []
    browser_url = ""
    raw_url = str(row.get("url") or "").strip()
    if raw_url.startswith(("https://", "http://")):
        from urllib.parse import urlsplit
        host = (urlsplit(raw_url).hostname or "").lower()
        if not allowlist or _host_in_allowlist(host, allowlist):
            browser_url = raw_url
    source_id = str(row.get("source_id") or row.get("id") or "").strip()
    if not source_id and not browser_url:
        return {
            "ok": False,
            "error": "Item is missing plugin source_id and has no allowlisted source URL.",
            "urls": [],
            "browser_url": "",
            "allowlist": allowlist,
        }
    result = None
    if source_id:
        sr_payload = {
            "source_id": source_id,
            "title": str(row.get("title") or source_id),
            "platform": row.get("platform") or None,
            "size_bytes": row.get("size_bytes"),
            "url": raw_url or None,
            "extra": row.get("extra") if isinstance(row.get("extra"), dict) else {},
        }
        try:
            result = SearchResult(**sr_payload)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Invalid plugin search result payload: {exc}",
                "urls": [],
                "browser_url": "",
                "allowlist": allowlist,
            }
    if result is not None and ("importer" in caps or "stream" in caps):
        fetcher = _build_fetcher(HttpxFetcher)
        try:
            with PluginProcess(plugin_dir=plugin.path, manifest=plugin.manifest,
                               config=getattr(plugin, "config", {}) or {},
                               fetcher=fetcher,
                               secrets=_plugin_secrets(plugin),
                               allow_unsandboxed=_unsandboxed()) as proc:
                if "importer" in caps:
                    try:
                        plan = proc.plan(result)
                        for f in getattr(plan, "files", ()) or ():
                            u = str(getattr(f, "url", "") or "").strip()
                            if u:
                                urls.append({
                                    "url": u,
                                    "filename": str(getattr(f, "filename", "") or ""),
                                    "size_bytes": getattr(f, "size_bytes", None),
                                })
                    except Exception:
                        pass
                if "stream" in caps and not browser_url:
                    try:
                        st = proc.resolve_stream(result)
                        su = str(getattr(st, "target", "") or "").strip()
                        if su.startswith(("https://", "http://")):
                            browser_url = su
                    except Exception:
                        pass
        finally:
            fetcher.close()
    if not urls and browser_url:
        urls.append({"url": browser_url, "filename": str(row.get("title") or ""), "size_bytes": row.get("size_bytes")})
    if not browser_url and urls:
        first_u = urls[0]["url"]
        if first_u.startswith(("https://", "http://")):
            browser_url = first_u
    return {
        "ok": bool(urls or browser_url),
        "error": "" if (urls or browser_url) else "No downloadable or browser URL available for this item.",
        "urls": urls,
        "browser_url": browser_url,
        "allowlist": allowlist,
    }


def _host_in_allowlist(host: str, allowlist: list[str]) -> bool:
    h = str(host or "").strip().lower()
    if not h:
        return False
    for pattern in allowlist or ():
        p = str(pattern or "").strip().lower()
        if not p:
            continue
        if p.startswith("*."):
            suffix = p[1:]
            if h.endswith(suffix) and len(h) > len(suffix):
                return True
        elif h == p:
            return True
    return False


def _wrap_plugin_cookie_transport(inner, cookie: str, allowlist: list[str]):
    """Attach a plugin's session_cookie secret ONLY to allowlisted HTTPS hosts."""
    clean_cookie = str(cookie or "").strip()
    if not clean_cookie or "\r" in clean_cookie or "\n" in clean_cookie:
        return inner
    import httpx

    class _PluginCookieTransport(httpx.BaseTransport):
        def __init__(self, base):
            self._base = base if base is not None else httpx.HTTPTransport()
            self._owns_base = base is None

        def handle_request(self, request):
            if (
                request.url.scheme == "https"
                and _host_in_allowlist(request.url.host or "", allowlist)
                and "cookie" not in {k.lower() for k in request.headers.keys()}
            ):
                request.headers["Cookie"] = clean_cookie
            return self._base.handle_request(request)

        def close(self):
            if self._owns_base:
                self._base.close()

    return _PluginCookieTransport(inner)


def _set_enabled(slug: str, on: bool) -> dict:
    """Toggle enable/disable through the registry directly — no subprocess."""
    try:
        _, registry = _import()
        reg = registry.Registry(HOME)
        reg.set_enabled(slug, on)
        return {"ok": True, "out": f"{'enabled' if on else 'disabled'} {slug}",
                "err": "", "code": 0}
    except Exception as exc:
        # fall back to the CLI verb
        return _run_cli("plugin", "enable" if on else "disable", slug)


def enable(slug: str) -> dict:
    return _set_enabled(slug, True)


def disable(slug: str) -> dict:
    return _set_enabled(slug, False)


def uninstall(slug: str) -> dict:
    """ROM Hub has no uninstall, and saying so beats a usage dump.

    Neither the CLI nor `registry.Registry` implements one -- `plugin` offers
    install, browse, list, enable, disable, assets, config and secret, and the
    registry has install/get/installed/set_enabled/set_config and nothing that
    removes. Shelling out to `plugin uninstall` therefore printed argparse's
    list of valid choices, which reads like a bug in ROMarr rather than a
    capability the Hub does not have.

    Disabling is the supported way to stop a plugin being used: it drops out of
    the fan-out and any command aimed at it refuses. Removing the directory by
    hand would leave the registry's state.json still listing it, which is why
    that is not done from here either.
    """
    return {
        "ok": False,
        "out": "",
        "err": (
            f"ROM Hub cannot uninstall a plugin: neither its CLI nor its "
            f"registry implements one. Disable {slug!r} instead -- it then "
            f"drops out of search and every command aimed at it refuses. To "
            f"remove it from disk entirely, delete "
            f"$ROM_HUB_HOME/plugins/{slug} and its entry in "
            f"$ROM_HUB_HOME/state.json together; removing only one of the two "
            f"leaves the registry inconsistent."
        ),
        "code": -1,
    }


# Applied at import so in-process Hub calls see the same backend the CLI does.
for _k, _v in _backend_env().items():
    os.environ.setdefault(_k, _v)


# --------------------------------------------------------- Igir v5.8.1 1G1R --

IGIR_VERSION = "5.8.1"
IGIR_RELEASE_URL = "https://github.com/emmercm/igir/releases/tag/v5.8.1"

DEFAULT_IGIR_PROFILE = {
    "commands": ["copy", "extract", "test", "report"],
    "input_dirs": ["/downloads/rom-hub"],
    "output_dir": "/library/roms/{romm}",
    "dat_dirs": ["/config/dats"],
    "single_1g1r": True,
    "prefer_verified": True,
    "prefer_good": True,
    "prefer_revision": "newer",
    "prefer_retail": True,
    "prefer_regions": ["USA", "WORLD", "EUR", "JPN"],
    "prefer_languages": ["EN"],
    "strict_regions": False,
    "strict_languages": False,
    "filter_regions": [],
    "filter_languages": [],
    "no_demos": True,
    "no_prototypes": True,
    "no_betas": True,
    "no_unlicensed": False,
    "no_bios": False,
    "prefer_hardlinks": False,
    "dry_run": True,
}

_IGIR_REGION_MAP = {
    "usa": "USA", "us": "USA", "world": "WORLD",
    "europe": "EUR", "eur": "EUR", "eu": "EUR",
    "japan": "JPN", "jpn": "JPN", "jp": "JPN",
    "australia": "AUS", "aus": "AUS", "uk": "UK",
    "united kingdom": "UK", "canada": "CAN", "can": "CAN",
    "france": "FRA", "germany": "GER", "spain": "SPA",
    "italy": "ITA", "korea": "KOR", "china": "CHN",
    "taiwan": "TWN", "brazil": "BRA", "asia": "ASI",
}


def igir_profile_from_settings(settings: dict | None = None) -> dict:
    """Derive Igir defaults from ROMarr's saved Settings instead of hard-coded lists."""
    profile = dict(DEFAULT_IGIR_PROFILE)
    if not isinstance(settings, dict):
        return profile
    raw_regions = settings.get("preferred_regions")
    if isinstance(raw_regions, (list, tuple)) and raw_regions:
        mapped = []
        for r in raw_regions:
            token = str(r or "").strip()
            if not token:
                continue
            code = _IGIR_REGION_MAP.get(token.lower(), token.upper())
            if code not in mapped:
                mapped.append(code)
        if mapped:
            profile["prefer_regions"] = mapped
    raw_langs = settings.get("preferred_languages")
    if isinstance(raw_langs, str):
        raw_langs = [c for c in raw_langs.split(",") if c.strip()]
    if isinstance(raw_langs, (list, tuple)) and raw_langs:
        langs = list(dict.fromkeys(str(c).strip().upper() for c in raw_langs if str(c).strip()))
        if langs:
            profile["prefer_languages"] = langs
    dat_path = str(settings.get("dat_path") or "").strip()
    if dat_path:
        profile["dat_dirs"] = [dat_path]
    if settings.get("prefer_hardlinks"):
        profile["prefer_hardlinks"] = True
    if str(settings.get("region_mode") or "").lower() == "strict":
        profile["strict_regions"] = True
    return profile


def igir_status(settings: dict | None = None) -> dict:
    """Identify the bundled or locally installed executable and its version."""
    import re
    import shutil
    import subprocess

    binary = shutil.which("igir")
    version = ""
    if binary:
        try:
            proc = subprocess.run([binary, "--help"], capture_output=True,
                                  text=True, timeout=10)
            match = re.search(r"\bv(\d+\.\d+\.\d+)\b", proc.stdout or "")
            if proc.returncode == 0 and match:
                version = match[1]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {
        "available": bool(version),
        "binary": binary or "",
        "version": version,
        "target_version": IGIR_VERSION,
        "release_url": IGIR_RELEASE_URL,
        "install_cmd": f"npm install -g igir@{IGIR_VERSION}",
        "default_profile": igir_profile_from_settings(settings),
        "command_preview": " ".join(build_igir_command(igir_profile_from_settings(settings))),
    }


def build_igir_command(cfg: dict | None = None) -> list[str]:
    """Build an Igir v5.8.1 1G1R command line using ROMarr's region/verification basis."""
    merged = dict(DEFAULT_IGIR_PROFILE)
    if isinstance(cfg, dict):
        merged.update({k: v for k, v in cfg.items() if v is not None})

    allowed_cmds = ("copy", "move", "link", "extract", "zip", "test", "dir2dat", "fixdat", "clean", "report")
    cmds = [c for c in (merged.get("commands") or ["copy", "test", "report"]) if c in allowed_cmds]
    if not cmds:
        cmds = ["test", "report"]
    if merged.get("prefer_hardlinks") and "copy" in cmds and "link" not in cmds:
        cmds = ["link" if c == "copy" else c for c in cmds]
    # Igir treats link, extract, and zip as mutually exclusive; drop extract/zip whenever link is present.
    if "link" in cmds:
        cmds = [c for c in cmds if c not in ("extract", "zip")]
    if merged.get("dry_run"):
        cmds = [c for c in cmds if c in ("test", "report")] or ["test", "report"]

    args = ["igir", *cmds]
    for d in merged.get("dat_dirs") or []:
        if str(d).strip():
            args.extend(["--dat", str(d).strip()])
    for i in merged.get("input_dirs") or []:
        if str(i).strip():
            args.extend(["--input", str(i).strip()])

    out_dir = str(merged.get("output_dir") or "/library/roms/{romm}").strip()
    args.extend(["--output", out_dir])

    if merged.get("single_1g1r", True):
        args.append("--single")
        if merged.get("prefer_verified", True):
            args.append("--prefer-verified")
        if merged.get("prefer_good", True):
            args.append("--prefer-good")

        regions = [str(r).strip().upper() for r in (merged.get("prefer_regions") or []) if str(r).strip()]
        if regions:
            args.extend(["--prefer-region", ",".join(regions)])

        langs = [str(l).strip().upper() for l in (merged.get("prefer_languages") or []) if str(l).strip()]
        if langs:
            args.extend(["--prefer-language", ",".join(langs)])

        rev = str(merged.get("prefer_revision") or "").strip().lower()
        if rev in ("newer", "older"):
            args.extend(["--prefer-revision", rev])
        elif rev == "owned":
            args.extend(["--prefer-revision", "newer"])

        prefer_game_regex = str(merged.get("prefer_game_regex") or "").strip()
        if prefer_game_regex:
            args.extend(["--prefer-game-regex", prefer_game_regex])

        if merged.get("prefer_retail", True):
            args.append("--prefer-retail")

    filter_regions = [str(r).strip().upper() for r in (merged.get("filter_regions") or []) if str(r).strip()]
    if not filter_regions and merged.get("strict_regions"):
        filter_regions = [str(r).strip().upper() for r in (merged.get("prefer_regions") or []) if str(r).strip()]
    if filter_regions:
        args.extend(["--filter-region", ",".join(filter_regions)])

    # "Strict: only these languages" deliberately does NOT become
    # --filter-language. Igir derives a game's languages per name and drops
    # regional tags inside a list, so "(En-US,En-GB,Fr,De,Es,It)" reads as
    # French/German/Spanish/Italian and a USA English dump is filtered out of
    # the DAT (#507). Strict mode keeps --filter-region plus
    # --prefer-language; only an explicit filter_languages list is a hard gate.
    filter_langs = [str(l).strip().upper() for l in (merged.get("filter_languages") or []) if str(l).strip()]
    if filter_langs:
        args.extend(["--filter-language", ",".join(filter_langs)])

    if merged.get("no_demos", True):
        args.append("--no-demo")
    if merged.get("no_prototypes", True):
        args.append("--no-prototype")
    if merged.get("no_betas", True):
        args.append("--no-beta")
    if merged.get("no_unlicensed", False):
        args.append("--no-unlicensed")
    if merged.get("no_bios", False):
        args.append("--no-bios")

    return args


_IGIR_ARCHIVE_EXTS = frozenset({".zip", ".zipx", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz"})
_IGIR_ARCHIVE_ROM_TOKENS = frozenset({
    "arcade", "mame", "fbneo", "fba", "finalburn", "neogeo",
    "neogeoaes", "neogeomvs", "cps1", "cps2", "cps3",
})


def igir_timeout(default: int = 600) -> int:
    """Return the configured Igir subprocess timeout in seconds (ROMARR_IGIR_TIMEOUT)."""
    try:
        val = int(os.environ.get("ROMARR_IGIR_TIMEOUT", str(default)))
    except ValueError:
        return default
    return val if val > 0 else default


def _is_archive_rom_target(cfg: dict) -> bool:
    """Return True when the Igir target platform treats .zip/.7z archives as the ROM itself."""
    from . import platforms as _platforms

    explicit = str(cfg.get("platform") or "").strip()
    if explicit:
        p = _platforms.resolve(explicit)
        if p is not None:
            return bool(p.archive_is_the_rom)
        return explicit.lower() in _IGIR_ARCHIVE_ROM_TOKENS

    def _part_matches(text: str) -> bool:
        low = text.strip().lower()
        if not low or low.startswith("{") or low in ("roms", "library", "downloads", "config", "dats", "rom-hub", "input", "output"):
            return False
        if low in _IGIR_ARCHIVE_ROM_TOKENS:
            return True
        p = _platforms.resolve(low)
        return bool(p and p.archive_is_the_rom)

    out_dir = str(cfg.get("output_dir") or "").strip()
    if out_dir:
        for part in Path(out_dir).parts:
            if _part_matches(part):
                return True

    for d in cfg.get("input_dirs") or []:
        raw = str(d).strip()
        if raw:
            for part in Path(raw).parts:
                if _part_matches(part):
                    return True

    import re as _re
    _dat_token_re = _re.compile(r"(?:^|[^a-z0-9])(mame|fbneo|finalburn|neo\s*geo|arcade)(?:$|[^a-z0-9])")
    for d in cfg.get("dat_dirs") or []:
        raw = str(d).strip()
        if not raw:
            continue
        dp = Path(raw)
        if _dat_token_re.search(dp.name.lower()):
            return True
        if dp.is_dir():
            try:
                dat_files = [f for f in dp.iterdir() if f.is_file() and f.suffix.lower() in (".dat", ".xml")]
            except OSError:
                dat_files = []
            if dat_files and all(_dat_token_re.search(f.name.lower()) for f in dat_files[:20]):
                return True
    return False


def _parse_igir_found_games(csv_paths: list[Path]) -> list[str]:
    """Return unique FOUND game names from one or more Igir CSV reports."""
    import csv

    found: list[str] = []
    seen: set[str] = set()
    for csv_path in csv_paths:
        try:
            with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
                    if norm.get("status", "").upper() != "FOUND":
                        continue
                    game_name = norm.get("game name") or norm.get("game") or ""
                    if game_name and game_name not in seen:
                        seen.add(game_name)
                        found.append(game_name)
        except OSError:
            continue
    return found


def _build_prefer_game_regex(game_names: list[str], max_len: int = 16000) -> tuple[str, bool]:
    """Build an anchored escaped alternation regex for Igir --prefer-game-regex."""
    import re

    escaped: list[str] = []
    total = 4  # ^(...)$
    truncated = False
    for name in game_names:
        part = re.escape(name)
        added = len(part) + (1 if escaped else 0)
        if total + added > max_len:
            truncated = True
            break
        escaped.append(part)
        total += added
    if not escaped:
        return "", False
    return f"^({'|'.join(escaped)})$", truncated


def _input_has_archives(input_dirs: list[str] | tuple[str, ...], max_files: int = 50000) -> bool:
    """Return True if any input path/glob contains an archive (or if scan cap is exceeded)."""
    import glob

    scanned = 0
    for raw in input_dirs or []:
        raw_str = str(raw).strip()
        if not raw_str:
            continue
        if any(ch in raw_str for ch in ("*", "?", "[")):
            matches = glob.glob(raw_str, recursive=True)
            if not matches:
                return True
            paths = [Path(m) for m in matches]
        else:
            paths = [Path(raw_str)]
        for p in paths:
            if not p.exists():
                continue
            if p.is_file():
                if p.suffix.lower() in _IGIR_ARCHIVE_EXTS:
                    return True
                continue
            for _dirpath, _dirnames, filenames in os.walk(p):
                for fname in filenames:
                    if Path(fname).suffix.lower() in _IGIR_ARCHIVE_EXTS:
                        return True
                    scanned += 1
                    if scanned >= max_files:
                        # Conservative: never treat an incomplete scan as archive-free.
                        return True
    return False


def parse_igir_report_csv(csv_path: Path, limit: int = 100) -> dict:
    """Parse an Igir CSV report and summarize counts plus MISSING and UNUSED entries."""
    import csv

    counts: dict[str, int] = {}
    missing: list[dict[str, str]] = []
    unused: list[dict[str, str]] = []
    try:
        with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
                status = norm.get("status", "").upper()
                if not status:
                    continue
                counts[status] = counts.get(status, 0) + 1
                dat_name = norm.get("dat name") or norm.get("dat") or ""
                game_name = norm.get("game name") or norm.get("game") or ""
                rom_files = norm.get("rom files") or norm.get("rom") or ""
                input_files = norm.get("input files") or norm.get("input") or norm.get("file") or ""
                if status == "MISSING" and len(missing) < limit:
                    missing.append({"dat": dat_name, "game": game_name or rom_files, "rom": rom_files})
                elif status == "UNUSED" and len(unused) < limit:
                    unused.append({"dat": dat_name, "file": input_files or rom_files or game_name})
    except OSError:
        return {"file": str(csv_path), "counts": {}, "missing": [], "unused": []}
    return {
        "file": str(csv_path),
        "counts": counts,
        "missing": missing,
        "unused": unused,
    }


@contextmanager
def _igir_cache_acquire(scratch: str):
    """Hold a per-cache, cross-process lock and yield (cache_path, cache_mode)."""
    cache = Path(scratch) / "cache.json"
    mode = "disabled"
    configured = os.environ.get("ROMARR_IGIR_CACHE", "").strip()
    with ExitStack() as stack:
        if configured.casefold() != "off":
            try:
                persistent = (Path(configured).expanduser().resolve() if configured
                              else HOME.resolve() / "igir-cache.json")
                persistent.parent.mkdir(parents=True, exist_ok=True)
                # Igir may replace the cache. Keep the lock on a stable sidecar
                # and let the operating system release it when this handle closes.
                lock = stack.enter_context(persistent.with_name(persistent.name + ".lock").open("a+b"))
                if os.name == "nt":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                mode = "scratch"  # A busy or unwritable location falls back to scratch.
            else:
                cache = persistent
                mode = "persistent"
        yield cache, mode


@contextmanager
def _igir_cache_path(scratch: str):
    """Hold a per-cache, cross-process lock while Igir uses the persistent cache."""
    with _igir_cache_acquire(scratch) as (cache, _mode):
        yield cache


_IGIR_LEFTOVER_RE = None


def _find_igir_leftovers(output_dir: str, since_ts: float, *, remove: bool = False, limit: int = 100) -> list[str]:
    """Find (and optionally remove) Igir leftover temp files (<name>.<ext>.<random>) newer than since_ts."""
    import re

    global _IGIR_LEFTOVER_RE
    if _IGIR_LEFTOVER_RE is None:
        _IGIR_LEFTOVER_RE = re.compile(
            r"\.(?:iso|bin|cue|gdi|chd|rvz|wbfs|gcz|ciso|nsp|xci|nsz|zip|7z|rar|rom|nes|sfc|smc|"
            r"gba|gb|gbc|nds|3ds|n64|z64|v64|md|gen|sms|pce|a26|psx|pkg|pbp|cso|img|mdf)\.[a-z0-9]{4,16}$",
            re.IGNORECASE,
        )
    raw = str(output_dir or "").strip()
    if not raw:
        return []
    # Strip trailing Igir token segments like /{romm}
    parts = Path(raw).parts
    static_parts: list[str] = []
    for part in parts:
        if "{" in part or "}" in part:
            break
        static_parts.append(part)
    if not static_parts:
        return []
    root = Path(*static_parts)
    if not root.is_dir():
        return []
    found: list[str] = []
    scanned = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            scanned += 1
            if scanned > 50000:
                return found
            if not _IGIR_LEFTOVER_RE.search(fname):
                continue
            fpath = Path(dirpath) / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            if st.st_mtime >= since_ts - 2.0:
                found.append(str(fpath))
                if remove:
                    try:
                        fpath.unlink()
                    except OSError:
                        pass
                if len(found) >= limit:
                    return found
    return found


def run_igir(cfg: dict | None = None, timeout: int | None = None) -> dict:
    """Execute Igir with the configured timeout, or preview the command."""
    import logging
    import shlex
    import subprocess
    import tempfile
    import time
    import uuid

    if timeout is None:
        timeout = igir_timeout()

    effective_cfg = dict(cfg) if isinstance(cfg, dict) else {}
    archive_fallback = False
    warnings: list[str] = []
    archive_rom_target = _is_archive_rom_target(effective_cfg)

    cmd = build_igir_command(effective_cfg)
    commands = cmd[1:next(i for i, arg in enumerate(cmd) if arg.startswith("--"))]
    if archive_rom_target and not effective_cfg.get("dry_run"):
        if "extract" in commands:
            effective_cfg["commands"] = [c for c in commands if c != "extract"] or ["copy", "test", "report"]
            warnings.append(
                "Archive-ROM platform detected (Arcade/MAME/FBNeo/Neo Geo): "
                "disabled extract so ROM .zip archives stay intact."
            )
            cmd = build_igir_command(effective_cfg)
            commands = cmd[1:next(i for i, arg in enumerate(cmd) if arg.startswith("--"))]
    if (
        "link" in commands
        and not effective_cfg.get("dry_run")
        and not effective_cfg.get("force_link")
        and _input_has_archives(effective_cfg.get("input_dirs") or DEFAULT_IGIR_PROFILE["input_dirs"])
    ):
        archive_fallback = True
        effective_cfg["prefer_hardlinks"] = False
        if archive_rom_target:
            warnings.append(
                "Archived files were detected for an archive-ROM platform (Arcade/Neo Geo). "
                "Igir link mode cannot read archives, so this run fell back to copy + zip (keeping archives intact)."
            )
            effective_cfg["commands"] = [
                "copy",
                "zip",
                *[c for c in commands if c not in ("link", "copy", "extract", "zip")],
            ]
        else:
            warnings.append(
                "Archived files (.zip/.zipx/.7z/.rar) or unresolved glob inputs were detected. "
                "Igir link mode cannot read archives, so this run fell back to copy + extract."
            )
            effective_cfg["commands"] = [
                "copy",
                "extract",
                *[c for c in commands if c not in ("link", "copy", "extract", "zip")],
            ]
        cmd = build_igir_command(effective_cfg)
        commands = cmd[1:next(i for i, arg in enumerate(cmd) if arg.startswith("--"))]

    reports = HOME.resolve() / "igir-reports"
    run_id = uuid.uuid4().hex[:8]
    if "report" in commands:
        cmd.extend(["--report-output", str(reports / f"igir-%x-{run_id}.csv")])
    cmd_str = " ".join(shlex.quote(part) for part in cmd)
    if effective_cfg.get("preview_only"):
        res: dict = {"ok": True, "command": cmd_str, "out": f"Planned 1G1R command: {cmd_str}", "err": ""}
        if archive_fallback:
            res["archive_fallback"] = True
        if warnings:
            res["warning"] = " ".join(warnings)
        return res
    status = igir_status()
    if not status["available"]:
        res = {
            "ok": False,
            "command": cmd_str,
            "error": ("Igir is unavailable in this ROMarr runtime. Update the Docker image "
                      "to a build that bundles Igir, or install the executable where ROMarr runs."),
            "out": "",
        }
        if archive_fallback:
            res["archive_fallback"] = True
        if warnings:
            res["warning"] = " ".join(warnings)
        return res
    try:
        prefer_owned = (
            bool(effective_cfg.get("single_1g1r", True))
            and str(effective_cfg.get("prefer_revision") or "").strip().lower() == "owned"
            and not str(effective_cfg.get("prefer_game_regex") or "").strip()
        )
        if "report" in commands or prefer_owned:
            reports.mkdir(parents=True, exist_ok=True)
        owned_matched = 0
        cache_mode = "disabled"
        run_started = time.time()
        with tempfile.TemporaryDirectory(prefix="romarr-igir-") as scratch:
            with _igir_cache_acquire(scratch) as (cache, cache_mode):
                if cache_mode == "scratch":
                    msg = (
                        "Another Igir run is already using the persistent cache; "
                        "this run used an empty scratch cache and may re-hash files."
                    )
                    logging.getLogger(__name__).warning("Igir cache busy: %s", msg)
                    warnings.append(msg)
                if prefer_owned:
                    pass1_id = uuid.uuid4().hex[:8]
                    pass1_cfg = {
                        **effective_cfg,
                        "single_1g1r": False,
                        "dry_run": True,
                        "commands": ["report"],
                    }
                    pass1_cmd = build_igir_command(pass1_cfg)
                    pass1_cmd.extend(["--report-output", str(reports / f"igir-owned-%x-{pass1_id}.csv")])
                    p1_proc = subprocess.run(
                        [status["binary"], *pass1_cmd[1:], "--cache-path", str(cache), "--temp-dir", scratch],
                        capture_output=True, text=True, timeout=timeout, env=_host_env(),
                    )
                    pass1_csvs = sorted(reports.glob(f"igir-owned-*-{pass1_id}.csv"))
                    found_games = _parse_igir_found_games(pass1_csvs) if p1_proc.returncode == 0 else []
                    for p1 in pass1_csvs:
                        try:
                            p1.unlink()
                        except OSError:
                            pass
                    if p1_proc.returncode != 0:
                        warnings.append(
                            "Owned-title discovery pass did not complete cleanly; falling back to newest revision."
                        )
                    if found_games:
                        owned_matched = len(found_games)
                        pattern, regex_truncated = _build_prefer_game_regex(found_games)
                        if pattern:
                            effective_cfg["prefer_game_regex"] = pattern
                            cmd = build_igir_command(effective_cfg)
                            commands = cmd[1:next(i for i, arg in enumerate(cmd) if arg.startswith("--"))]
                            if "report" in commands:
                                cmd.extend(["--report-output", str(reports / f"igir-%x-{run_id}.csv")])
                            cmd_str = " ".join(shlex.quote(part) for part in cmd)
                        if regex_truncated:
                            warnings.append(
                                "Large owned library: --prefer-game-regex was capped to fit command-line limits."
                            )
                proc = subprocess.run(
                    [status["binary"], *cmd[1:], "--cache-path", str(cache), "--temp-dir", scratch],
                    capture_output=True, text=True, timeout=timeout, env=_host_env(),
                )
        report_data = None
        if "report" in commands and reports.is_dir():
            matches = sorted(
                reports.glob(f"igir-*-{run_id}.csv"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if matches:
                report_data = parse_igir_report_csv(matches[0])
        res = {
            "ok": proc.returncode == 0,
            "command": cmd_str,
            "out": (proc.stdout or "")[-4000:],
            "err": (proc.stderr or "")[-2000:],
            "code": proc.returncode,
            "cache": cache_mode,
        }
        if proc.returncode != 0 and not effective_cfg.get("dry_run"):
            do_cleanup = bool(effective_cfg.get("cleanup_leftovers"))
            leftovers = _find_igir_leftovers(
                str(effective_cfg.get("output_dir") or DEFAULT_IGIR_PROFILE["output_dir"]),
                run_started,
                remove=do_cleanup,
            )
            if leftovers:
                res["leftover_temps"] = leftovers
                if do_cleanup:
                    warnings.append(f"Removed {len(leftovers)} leftover temp file(s) from failed run.")
                else:
                    warnings.append(
                        f"Leftover temp file(s) from failed run found in output folder ({len(leftovers)}): "
                        + ", ".join(Path(p).name for p in leftovers[:5])
                    )
        if prefer_owned:
            res["owned_matched"] = owned_matched
        if archive_fallback:
            res["archive_fallback"] = True
        if warnings:
            res["warning"] = " ".join(warnings)
        if report_data is not None:
            res["report"] = report_data
        return res
    except subprocess.TimeoutExpired:
        out_res: dict = {"ok": False, "command": cmd_str, "error": f"Igir timed out after {timeout} seconds", "out": ""}
        if not effective_cfg.get("dry_run"):
            do_cleanup = bool(effective_cfg.get("cleanup_leftovers"))
            leftovers = _find_igir_leftovers(
                str(effective_cfg.get("output_dir") or DEFAULT_IGIR_PROFILE["output_dir"]),
                run_started,
                remove=do_cleanup,
            )
            if leftovers:
                out_res["leftover_temps"] = leftovers
                out_res["warning"] = (
                    f"Removed {len(leftovers)} leftover temp file(s) after timeout."
                    if do_cleanup else
                    f"Leftover temp file(s) from timed-out run found in output folder ({len(leftovers)}): "
                    + ", ".join(Path(p).name for p in leftovers[:5])
                )
        return out_res
    except Exception as exc:
        return {"ok": False, "command": cmd_str, "error": str(exc), "out": ""}


# --------------------------------------------------- Devices (fleet) API --
#
# Two different kinds of device, and the page treats them differently:
#
#   kind "files"  a device whose frontend reads a ROM folder (ES-DE, RetroPie,
#                 Batocera, EmuDeck, Android handhelds). ROMarr plans an Igir
#                 copy of verified games into that folder, laid out with the
#                 frontend's own platform folder names (the Igir token), and,
#                 when the device is remote, the rsync/rclone step to get there.
#   kind "app"    a device running an app that talks to your library server
#                 (Argosy, Grout, DeckRommSync, RetroArch cloud sync, console
#                 feeds). Nothing is copied; the plan is the setup steps.
#
# Plans are non-destructive unless the caller asks for a mirror: no Igir
# `clean`, no `rsync --delete`, `rclone copy` rather than `rclone sync`. A
# device folder usually holds games and saves that are not in the library.

DEVICE_PROFILES: list[dict] = [
    {
        "id": "es-de",
        "kind": "files",
        "name": "ES-DE (EmulationStation Desktop Edition)",
        "category": "Desktop and handheld frontend",
        "protocol": "Folder, SMB/NFS share or SSH",
        "default_path": "~/ROMs",
        "default_ssh_host": "user@device.local",
        "gamelist_format": "esde",
        "igir_token": "{es}",
        "description": "ES-DE on Windows, macOS, Linux or Android. Games are copied into its ROMs folder with ES-DE's platform folder names.",
    },
    {
        "id": "retropie-arcadepunks",
        "kind": "files",
        "name": "RetroPie (Raspberry Pi, including ArcadePunks RetroPie images)",
        "category": "Raspberry Pi and arcade cabinets",
        "protocol": "SSH (rsync) or the \\\\retropie\\roms share",
        "default_path": "/home/pi/RetroPie/roms",
        "default_ssh_host": "pi@retropie.local",
        "gamelist_format": "esde",
        "igir_token": "{es}",
        "description": "RetroPie uses EmulationStation folder names under /home/pi/RetroPie/roms.",
    },
    {
        "id": "rpi-batocera-arcadepunks",
        "kind": "files",
        "name": "Batocera (including Arcade Punks Batocera images)",
        "category": "Raspberry Pi, PC and arcade cabinets",
        "protocol": "SSH (rsync) or the \\\\batocera\\share\\roms share",
        "default_path": "/userdata/roms",
        "default_ssh_host": "root@batocera.local",
        "gamelist_format": "esde",
        "igir_token": "{batocera}",
        "description": "Batocera 40+ and Arcade Punks Batocera packs keep ROMs under /userdata/roms with Batocera's folder names.",
    },
    {
        "id": "steamos-deck",
        "kind": "files",
        "name": "Steam Deck / SteamOS (EmuDeck or RetroDECK)",
        "category": "Handheld PC",
        "protocol": "Folder, SD card or SSH",
        "default_path": "~/Emulation/roms",
        "default_ssh_host": "deck@steamdeck.local",
        "gamelist_format": "esde",
        "igir_token": "{es}",
        "description": "EmuDeck keeps ROMs in ~/Emulation/roms (or the same path on the SD card) with ES-DE folder names.",
    },
    {
        "id": "adreno-android-handhelds",
        "kind": "files",
        "name": "Android handhelds — Snapdragon / Adreno (Odin 2, Retroid Pocket, AYN, Ayaneo)",
        "category": "Android handheld",
        "protocol": "microSD card, MTP or SSH (Termux)",
        "default_path": "/storage/emulated/0/ROMs",
        "default_ssh_host": "user@android.local",
        "gamelist_format": "esde",
        "igir_token": "{romm}",
        "description": "For ES-DE Android, Daijisho or Beacon reading a ROMs folder on internal storage or the SD card.",
    },
    {
        "id": "argosy",
        "kind": "app",
        "name": "Argosy Launcher (Android)",
        "category": "App that connects to RomM",
        "protocol": "RomM API",
        "default_path": "",
        "gamelist_format": "romm-api",
        "igir_token": "{romm}",
        "description": "Android launcher that browses and launches your RomM library.",
        "setup": [
            "Install Argosy from its GitHub releases on the Android device.",
            "Add a server and enter your RomM address: {library_url}.",
            "Sign in with a RomM account (a dedicated one is best).",
        ],
    },
    {
        "id": "grout",
        "kind": "app",
        "name": "Grout (muOS / NextUI handhelds)",
        "category": "App that connects to RomM",
        "protocol": "RomM API",
        "default_path": "",
        "gamelist_format": "romm-api",
        "igir_token": "{romm}",
        "description": "Companion for Anbernic, Miyoo and TrimUI handhelds running muOS or NextUI; downloads games from RomM on the device.",
        "setup": [
            "Install Grout on the handheld following its README.",
            "Point it at your RomM address: {library_url}.",
            "Pick platforms on the device; Grout downloads into its own ROM folders.",
        ],
    },
    {
        "id": "deckrommsync",
        "kind": "app",
        "name": "DeckRommSync (Steam Deck)",
        "category": "App that connects to RomM",
        "protocol": "RomM API",
        "default_path": "",
        "gamelist_format": "romm-api",
        "igir_token": "{romm}",
        "description": "Keeps a Steam Deck's EmuDeck library and saves in step with RomM.",
        "setup": [
            "Install DeckRommSync on the Steam Deck (desktop mode).",
            "Enter your RomM address: {library_url}.",
            "Choose which platforms to keep on the Deck.",
        ],
    },
    {
        "id": "retroarch-webdav",
        "kind": "app",
        "name": "RetroArch cloud sync (WebDAV)",
        "category": "Saves and states",
        "protocol": "WebDAV",
        "default_path": "",
        "gamelist_format": "webdav",
        "igir_token": "{romm}",
        "description": "RetroArch's built-in cloud sync keeps saves and states the same on every device.",
        "setup": [
            "In RetroArch: Settings > Saving > Cloud Sync, turn it on and choose WebDAV.",
            "Enter your library server's WebDAV address: {library_url}/webdav/.",
            "Use the same account on every device.",
        ],
    },
    {
        "id": "console-cfw-feeds",
        "kind": "app",
        "name": "Console homebrew feeds (Tinfoil, pkgj, pkgi, Kekatsu)",
        "category": "Console installers",
        "protocol": "HTTP feeds",
        "default_path": "",
        "gamelist_format": "feed",
        "igir_token": "{romm}",
        "description": "Install straight onto a modded Switch, PS Vita, PSP, PS3 or DS from your RomM feeds.",
        "setup": [
            "On the console's installer (Tinfoil, pkgj, pkgi, Kekatsu), add a custom source.",
            "Use your RomM feed address: {library_url}/api/feeds/.",
        ],
    },
]

TRANSPORTS = ("local", "ssh", "rclone")


def _device(device_id: str) -> dict | None:
    return next((p for p in DEVICE_PROFILES if p["id"] == device_id), None)


def _device_root(path: str) -> str:
    """The device's ROM folder without a per-platform placeholder.

    Earlier plans asked for `.../roms/{platform}`, which Igir does not expand
    (it would create a folder literally named `{platform}`). The platform
    folder is the profile's Igir token, appended by the plan.
    """
    root = str(path or "").strip().rstrip("/")
    for placeholder in ("{platform}", "{romm}", "{es}", "{batocera}"):
        if root.endswith("/" + placeholder):
            root = root[: -len(placeholder) - 1]
    return root


def fleet_profiles() -> dict:
    """Every supported device, grouped by kind, and whether Igir is installed."""
    return {
        "profiles": DEVICE_PROFILES,
        "kinds": {
            "files": "Copy games onto the device's ROM folder",
            "app": "The device runs an app that connects to your library server",
        },
        "igir": igir_status(),
    }


def build_fleet_sync_plan(spec: dict | None = None) -> dict:
    """Plan getting games onto one device: commands for folders, steps for apps.

    Nothing runs here. The plan is shown to the user, who previews it and runs
    it on the machine that holds the library.
    """
    import shlex
    spec = spec if isinstance(spec, dict) else {}
    device_id = str(spec.get("device_id") or "es-de").strip()
    profile = _device(device_id)
    if profile is None:
        return {"ok": False, "error": f"unknown device {device_id!r}"}

    if profile["kind"] == "app":
        library_url = str(spec.get("library_url") or "").strip().rstrip("/") or "your RomM address"
        return {
            "ok": True,
            "kind": "app",
            "device": profile,
            "setup": [step.replace("{library_url}", library_url) for step in profile["setup"]],
            "steps": [],
            "igir_command": "",
            "network_sync_command": "",
            "gamelist_export_url": "",
        }

    transport = str(spec.get("transport") or "local").strip().lower()
    if transport not in TRANSPORTS:
        transport = "local"
    mirror = bool(spec.get("mirror", False))
    target_root = _device_root(spec.get("target_path") or profile["default_path"])
    source = (str(spec.get("source_path") or "").strip()
              or os.environ.get("LIBRARY_PATH") or "/roms")
    regions = [str(r).strip().upper()
               for r in (spec.get("prefer_regions") or ["USA", "WORLD", "EUR", "JPN"])
               if str(r).strip()]
    ssh_host = str(spec.get("ssh_host") or profile.get("default_ssh_host") or "user@device.local").strip()
    token = profile["igir_token"]
    # The operator runs the plan in their own shell. Each remote plan gets
    # a fresh, private directory in that operator's home, never a shared /tmp path.
    plan_id = uuid.uuid4().hex if transport != "local" else ""
    stage = f"~/.romarr-stage-{device_id}-{plan_id}" if plan_id else ""
    copy_root = f"{stage}/.complete/files" if stage else target_root
    output = f"{copy_root}/{token}"

    commands = ["copy", "extract", "test", "report"]
    if mirror and transport == "local":
        commands.insert(3, "clean")
    igir_cfg = {
        "input_dirs": [source],
        "output_dir": output,
        "dat_dirs": [str(spec.get("dat_dir") or "/config/dats")],
        "single_1g1r": bool(spec.get("single_1g1r", True)),
        "prefer_verified": True,
        "prefer_good": True,
        "prefer_regions": regions,
        "dry_run": bool(spec.get("dry_run", False)),
    }

    def shell_arg(arg: str) -> str:
        # Keep a leading ~/ outside the quotes, or the shell never expands it
        # and Igir writes into a folder literally named "~".
        if arg.startswith("~/"):
            return "~/" + shlex.quote(arg[2:])
        return shlex.quote(arg)

    def quoted(cmd: list[str]) -> str:
        return " ".join(shell_arg(x) for x in cmd)

    preview = quoted(build_igir_command({**igir_cfg, "commands": ["test", "report"], "dry_run": True}))
    copy = quoted(build_igir_command({**igir_cfg, "commands": commands}))
    resume = ""
    transfer = ""
    discard = ""
    if stage and not igir_cfg["dry_run"]:
        stage_arg = shell_arg(stage)
        ready_arg = shell_arg(f"{stage}/.complete")
        files_dir = shell_arg(copy_root)
        files_arg = shell_arg(copy_root + "/")
        # One private claim serializes Copy, Resume and Send. A successful
        # Send permanently retires the plan before cleanup can remove any
        # files; keep the empty claim as a tombstone even if cleanup fails.
        # A killed shell can leave a claim behind: generate a new plan then.
        claim_arg = shell_arg(f"{stage}.claim")

        # Serialize all plans for the same configured endpoint (not profile).
        # Keep the latest verified snapshot's authority in the operator's home.
        remote = target_root[2:] if target_root.startswith("~/") else target_root
        endpoint = ssh_host + ":" + remote if transport == "ssh" else target_root
        destination_id = hashlib.sha256(f"{transport}\0{endpoint}".encode()).hexdigest()
        destination = shell_arg(f"~/.romarr-destination-{destination_id}")
        destination_lock = f"{destination}/lock"
        current = f"{destination}/current"
        destination_check = (
            f'test -n "$(find {destination} -prune -type d '
            '-user "$(id -un)" -perm 0700 -print)"'
        )

        def claim(command: str, *, for_destination: bool = True) -> str:
            release_destination = (
                f'if test "$destination_locked" = 1; then rmdir -- {destination_lock}; fi; '
                if for_destination else ""
            )
            acquire_destination = (
                f'(mkdir -m 700 -- {destination} 2>/dev/null || test -d {destination}) '
                f'&& {destination_check} && mkdir -m 700 -- {destination_lock} || exit 1; '
                'destination_locked=1; '
                if for_destination else ""
            )
            return (
                f'(mkdir -m 700 -- {claim_arg} || exit 1; '
                'retired=0; destination_locked=0; '
                f"trap '{release_destination}if test \"$retired\" = 0; then rmdir -- {claim_arg}; fi' 0; "
                "trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM; "
                f'{acquire_destination}{command})'
            )

        # Set authority under the destination lock before exposing .complete.
        # If promotion fails, no stale completion is allowed to send.
        publish_snapshot = (
            f'test ! -L {current} && test ! -d {current} && '
            f'authority=$(mktemp {destination}/.current-XXXXXX) && '
            f'printf "%s\\n" {plan_id} > "$authority" && mv -f -- "$authority" {current}'
        )
        snapshot_check = (
            f'(test -f {current} && test ! -L {current} '
            f'&& test "$(cat {current})" = {plan_id} || '
            ' { printf "%s\\n" "This snapshot is no longer current; generate a new plan." >&2; false; })'
        )

        # Only reuse the operator's exact private directory. The completion
        # marker sits outside the files sent to the device.
        stage_check = (
            f'test -n "$(find {stage_arg} -prune -type d '
            '-user "$(id -un)" -perm 0700 -print)"'
        )
        # Igir 5.8.1 can exit zero on SIGINT or write a FOUND report
        # after failed writes/tests (#2667). Its cleaner also skips directories
        # it did not write to. Retry into a fresh private tree so abandoned
        # output cannot be sent. Promote only the verified attempt.
        attempt_args = build_igir_command({**igir_cfg, "commands": commands})
        output_idx = attempt_args.index(output)
        attempt_copy = (
            f'{quoted(attempt_args[:output_idx])} "$report_dir/files"/{shlex.quote(token)} '
            f'{quoted(attempt_args[output_idx + 1:])}'
        )
        complete_copy = (
            f'(report_dir=$(mktemp -d {stage_arg}/.report-XXXXXX) && '
            f'{attempt_copy} --report-output "$report_dir/finished.csv" '
            '--debug-log "$report_dir/copy.log" && '
            'test -d "$report_dir/files" && test ! -L "$report_dir/files" && '
            'test -s "$report_dir/finished.csv" && test -s "$report_dir/copy.log" && '
            r'''grep -qE '^\[[^]]+\] (TRACE|DEBUG|INFO|WARN|ERROR|NOTICE): ' '''
            '"$report_dir/copy.log" && '
            r'''(if grep -qE '^\[[^]]+\] ERROR: ' "$report_dir/copy.log"; '''
            'then false; else test "$?" -eq 1; fi) && '
            f'test ! -e {ready_arg} && test ! -L {ready_arg} && '
            f'{publish_snapshot} && mv -- "$report_dir" {ready_arg})'
        )
        resume = (
            f"{stage_check} && test ! -e {ready_arg} && test ! -L {ready_arg} && {complete_copy}"
        )
        copy = f"mkdir -m 700 -- {stage_arg} && {complete_copy}"

        if transport == "ssh":
            delete = " --delete-after" if mirror else ""
            # rsync resolves a relative remote path from the login's home folder.
            transfer = (f"rsync -avz --progress{delete} {files_arg} "
                        f"{shlex.quote(ssh_host + ':' + remote + '/')}")
        else:
            verb = "sync" if mirror else "copy"
            transfer = f"rclone {verb} {files_arg} {shlex.quote(target_root + '/')} --progress"
        transfer = (
            f"{stage_check} && test -d {ready_arg} && test ! -L {ready_arg} "
            f"&& test -d {files_dir} && test ! -L {files_dir} "
            f"&& {snapshot_check} && {transfer} && retired=1 && {stage_check} && rm -r -- {stage_arg}"
        )

        copy, resume, transfer = claim(copy), claim(resume), claim(transfer)
        discard = claim(f"{stage_check} && retired=1 && rm -r -- {stage_arg}", for_destination=False)

    gamelist = (f"/api/v1/frontend/export?format={profile['gamelist_format']}"
                if profile["gamelist_format"] in ("esde", "launchbox", "playnite") else "")

    steps = [
        {"title": "Preview: check what would be copied (changes nothing)", "command": preview},
        {"title": ("Copy verified games into the device folder" if transport == "local"
                   else "Copy verified games into a staging folder"), "command": copy},
    ]
    if resume:
        steps.append({"title": "Resume with a fresh staging copy if interrupted", "command": resume})
    if transfer:
        steps.append({"title": "Send games to the device and remove the completed staging copy",
                      "command": transfer})
    if gamelist:
        steps.append({"title": "Download the frontend's game list", "url": gamelist})
    if discard:
        steps.append({"title": "Only if abandoning this plan: discard its local staging copy",
                      "command": discard})

    warnings = []
    if mirror:
        warnings.append("Mirror is on: files on the device that are not in this set will be deleted.")
        if stage:
            warnings.append("Use only the latest completed plan for this destination from this shell operator's home. Regenerate older saved commands.")

    return {
        "ok": True,
        "kind": "files",
        "device": profile,
        "transport": transport,
        "mirror": mirror,
        "target_path": target_root,
        "output_path": output,
        "steps": steps,
        "warnings": warnings,
        "preview_command": preview,
        "igir_command": copy,
        "network_sync_command": transfer,
        "gamelist_export_url": gamelist,
    }


def mcp_manifest(base_url: str = "<YOUR_ROMARR_URL>") -> dict:
    """Describe the real MCP endpoint with placeholder-only owner connection examples."""
    from . import mcp
    endpoint = base_url.rstrip("/") + mcp.PATH
    return {"name": "romarr-mcp", "version": "1.0.0", "base_url": base_url,
            "endpoint": endpoint, "transport": "streamable-http", "stateless": True,
            "protocol_versions": list(mcp.VERSIONS), "tools": mcp.tools(),
            "writes": "Disabled unless ROMARR_MCP_WRITE=1; never enabled on Android",
            "mcp_client_config": {"mcpServers": {"romarr": {
                "type": "http", "url": endpoint,
                "headers": {"X-Api-Key": "<YOUR_ROMARR_API_KEY>"}}}},
            "stdio_config": {"mcpServers": {"romarr": {
                "command": "python", "args": ["-m", "romarr.mcp"],
                "env": {"ROMARR_URL": base_url, "ROMARR_API_KEY": "<YOUR_ROMARR_API_KEY>"}}}},
            "optional_desktop_control": {"name": "Open-Eyes", "required": False,
                "repository": "https://github.com/BlizzHacker/open-eyes"}}


# ---------------------------------------------- eXo2romm (eXoDOS -> RomM) --

EXO2ROMM_VERSION = "0.1.0"
EXO2ROMM_AUTHOR = "derkommutator"
EXO2ROMM_UPSTREAM_URL = "https://github.com/derkommutator/eXo2romm"
EXO2ROMM_PLUGIN_REPO = "https://git.romarr.app/romarr/rom-hub-exo2romm"
EXO2ROMM_CREDIT = (
    "Original creator: derkommutator (https://github.com/derkommutator/eXo2romm, "
    "The Unlicense). This plugin was inspired to assist with more users having this."
)
EXO2ROMM_INSPIRED_NOTE = (
    "This plugin was inspired to assist with more users having standalone eXoDOS "
    "game zips in RomM and ROMarr, building on derkommutator's eXo2romm."
)

DEFAULT_EXO2ROMM_PROFILE: dict[str, object] = {
    "dos_dir": "/data/eXoDOS/Content/eXo/eXoDOS/!dos",
    "output_dir": "/var/lib/romm/library/roms/dos",
    "error_log": "",
    "input_paths": [],
    "dry_run": True,
    "overwrite": False,
}

_EXO_NEEDLE = ".\\exodos\\"
_EXO_MOUNT_KEYWORDS = frozenset({"mount", "imgmount", "boot"})
_EXO_BOUNDARY_CHARS = ("", " ", "\t", '"', "\r")


def exo2romm_status() -> dict:
    """Return status, defaults, and upstream attribution for the eXo2romm plugin."""
    installed = False
    enabled = False
    try:
        _, registry = _import()
        info = _installed_slugs(registry).get("exo2romm")
        if info is not None:
            installed = True
            enabled = bool(info.get("enabled", False))
    except Exception:
        pass
    return {
        "available": True,
        "engine": "pure-python",
        "version": EXO2ROMM_VERSION,
        "plugin_slug": "exo2romm",
        "plugin_installed": installed,
        "plugin_enabled": enabled,
        "plugin_repo": EXO2ROMM_PLUGIN_REPO,
        "upstream_author": EXO2ROMM_AUTHOR,
        "upstream_url": EXO2ROMM_UPSTREAM_URL,
        "credit": EXO2ROMM_CREDIT,
        "inspired_note": EXO2ROMM_INSPIRED_NOTE,
        "default_profile": dict(DEFAULT_EXO2ROMM_PROFILE),
    }


def rewrite_exo_dosbox_conf_bytes(raw: bytes, top: str) -> tuple[bytes, int]:
    """Rewrite pack-root `.\\eXoDOS\\` mounts in `dosbox.conf` bytes while preserving EOLs.

    Mirrors `derkommutator/eXo2romm`: only lines starting cleanly (after optional
    leading whitespace and optional `@`) with `mount`, `imgmount`, or `boot` are
    edited via literal case-insensitive matching; comments and foreign paths stay untouched.
    """
    ltop = top.lower()
    nlen = len(_EXO_NEEDLE)
    out_chunks: list[bytes] = []
    rewritten = 0

    for raw_line in raw.splitlines(keepends=True):
        if raw_line.endswith(b"\r\n"):
            body, eol = raw_line[:-2], b"\r\n"
        elif raw_line.endswith(b"\n"):
            body, eol = raw_line[:-1], b"\n"
        elif raw_line.endswith(b"\r"):
            body, eol = raw_line[:-1], b"\r"
        else:
            body, eol = raw_line, b""

        line_str = body.decode("utf-8", errors="surrogateescape")
        probe = line_str.lstrip(" \t")
        if probe.startswith("@"):
            probe = probe[1:].lstrip(" \t")
        first_word = re.split(r"[ \t]+", probe, maxsplit=1)[0].lower() if probe else ""
        if first_word not in _EXO_MOUNT_KEYWORDS:
            out_chunks.append(raw_line)
            continue

        built: list[str] = []
        rest = line_str
        lc = rest.lower()
        while (pos := lc.find(_EXO_NEEDLE)) != -1:
            built.append(rest[:pos])
            after = rest[pos + nlen:]
            cafter = lc[pos + nlen:]

            cut = -1
            if cafter.startswith(ltop):
                nxt = cafter[len(ltop):len(ltop) + 1]
                if nxt == "\\":
                    cut = len(ltop) + 1
                elif nxt in _EXO_BOUNDARY_CHARS:
                    cut = len(ltop)

            if cut >= 0:
                built.append(".\\")
                rest = after[cut:]
                lc = rest.lower()
            else:
                nxt2 = cafter[:1]
                if nxt2 in _EXO_BOUNDARY_CHARS:
                    built.append(".\\")
                    rest = after
                    lc = rest.lower()
                else:
                    built.append(rest[pos:pos + nlen])
                    rest = after
                    lc = cafter

        built.append(rest)
        new_str = "".join(built)
        if new_str != line_str:
            rewritten += 1
        out_chunks.append(new_str.encode("utf-8", errors="surrogateescape") + eol)

    return b"".join(out_chunks), rewritten


def inspect_exo_zip(zip_path: Path) -> str:
    """Validate an eXoDOS `.zip` archive and return its single safe top-level directory."""
    import zipfile

    if not zip_path.is_file():
        raise ValueError(f"file not found: {zip_path}")
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("unreadable zip") from exc

    if not infos:
        raise ValueError("empty zip")

    has_slash = False
    tops: set[str] = set()
    root_non_dirs: set[str] = set()
    for info in infos:
        name = info.filename
        raw_name = getattr(info, "orig_filename", name) or name
        if not name and not raw_name:
            continue
        if "\\" in raw_name or "\\" in name:
            raise ValueError(f"unsafe backslash in zip member path: {raw_name!r}")
        if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
            raise ValueError(f"unsafe absolute zip member path: {name!r}")
        parts = [seg for seg in name.split("/") if seg]
        if any(seg == ".." for seg in parts):
            raise ValueError(f"unsafe traversal zip member path: {name!r}")
        if "/" in name:
            has_slash = True
        elif not info.is_dir():
            root_non_dirs.add(name)
        head = name.split("/", 1)[0]
        if head:
            tops.add(head)

    if len(tops) != 1:
        raise ValueError("zip does not unzip into a single top-level directory")
    if not has_slash:
        raise ValueError("files sit at the zip root (no subdirectory)")

    top = next(iter(tops))
    if top in root_non_dirs:
        raise ValueError(f"root file conflicts with top-level directory: {top!r}")
    if top in ("", ".", "..") or "\\" in top or "/" in top or ":" in top:
        raise ValueError(f"unsafe top-level directory name: {top!r}")
    return top


def _exo_append_error_log(error_log: Path, message: str) -> None:
    import datetime as _dt

    try:
        error_log.parent.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with error_log.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}  {message}\n")
    except OSError:
        pass


def repackage_exo_zip(
    zip_path: Path,
    dos_dir: Path,
    output_dir: Path,
    *,
    dry_run: bool = False,
    overwrite: bool = False,
    error_log: Path | None = None,
) -> dict:
    """Clone one eXoDOS zip into `output_dir` with rewritten `<top>/dosbox.conf`."""
    import datetime as _dt
    import shutil
    import tempfile
    import zipfile
    from pathlib import PurePosixPath

    zip_path = Path(zip_path)
    dos_dir = Path(dos_dir)
    output_dir = Path(output_dir)
    tag = zip_path.name

    try:
        top = inspect_exo_zip(zip_path)
        dos_base = dos_dir.resolve()
        src_conf = (dos_base / PurePosixPath(top).name / "dosbox.conf").resolve()
        if not src_conf.is_relative_to(dos_base):
            raise ValueError(f"template path escapes DOS_DIR: {top!r}")
        if not src_conf.is_file():
            raise ValueError(f'no dosbox.conf found in "{dos_dir / top}"')
    except ValueError as exc:
        msg = f"SKIP [{tag}]: {exc}"
        if error_log and not dry_run:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": "",
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}

    out_base = output_dir.resolve()
    if not tag or tag in (".", "..") or "/" in tag or "\\" in tag:
        msg = f"SKIP [{tag}]: unsafe output archive name"
        if error_log and not dry_run:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": top,
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}

    out_zip = out_base / tag
    if out_zip.parent != out_base or out_zip.is_symlink():
        msg = f"SKIP [{tag}]: unsafe output archive target"
        if error_log and not dry_run:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": top,
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}

    if out_zip.resolve() == zip_path.resolve():
        msg = f"SKIP [{tag}]: output archive path cannot overwrite input archive"
        if error_log and not dry_run:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": top,
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}

    if not dry_run and out_zip.exists() and not overwrite:
        return {
            "zip_path": str(zip_path),
            "status": "skipped_exists",
            "top_dir": top,
            "output_zip": str(out_zip),
            "rewritten_lines": 0,
            "detail": f"SKIP [{tag}]: output already exists: {out_zip} (left untouched)",
            "preview_conf": "",
        }

    try:
        raw_conf = src_conf.read_bytes()
        edited_conf, rewritten_lines = rewrite_exo_dosbox_conf_bytes(raw_conf, top)
    except OSError as exc:
        msg = f"SKIP [{tag}]: could not prepare edited dosbox.conf: {exc}"
        if error_log and not dry_run:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": top,
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}

    if dry_run:
        return {
            "zip_path": str(zip_path),
            "status": "dry_run",
            "top_dir": top,
            "output_zip": str(out_zip),
            "rewritten_lines": rewritten_lines,
            "detail": f"DRY-RUN [{tag}] -> {out_zip} ({rewritten_lines} mount line(s) rewritten from {top}/dosbox.conf)",
            "preview_conf": edited_conf.decode("utf-8", errors="replace")[:2000],
        }

    target_entry = f"{top}/dosbox.conf".casefold()
    tmp_path: Path | None = None
    try:
        out_base.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=out_base,
            prefix=f".{zip_path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = Path(tf.name)

        with zipfile.ZipFile(zip_path, "r") as src_zf, zipfile.ZipFile(tmp_path, "w") as dst_zf:
            for info in src_zf.infolist():
                if info.filename.rstrip("/").casefold() == target_entry:
                    continue
                new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                new_info.compress_type = info.compress_type
                new_info.external_attr = info.external_attr
                new_info.create_system = info.create_system
                if info.is_dir():
                    dst_zf.writestr(new_info, b"")
                else:
                    with src_zf.open(info, "r") as src_member, dst_zf.open(new_info, "w") as dst_member:
                        shutil.copyfileobj(src_member, dst_member, length=65536)

            conf_info = zipfile.ZipInfo(
                f"{top}/dosbox.conf",
                date_time=_dt.datetime.now().timetuple()[:6],
            )
            conf_info.compress_type = zipfile.ZIP_DEFLATED
            dst_zf.writestr(conf_info, edited_conf)

        if overwrite:
            os.replace(tmp_path, out_zip)
            tmp_path = None
        else:
            try:
                os.link(tmp_path, out_zip)
            except OSError as link_exc:
                if isinstance(link_exc, FileExistsError):
                    raise
                lock_path = out_base / f".{out_zip.name}.lock"
                lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
                os.close(lock_fd)
                try:
                    if out_zip.exists() or out_zip.is_symlink():
                        raise FileExistsError(f"output appeared concurrently: {out_zip}")
                    os.replace(tmp_path, out_zip)
                    tmp_path = None
                finally:
                    lock_path.unlink(missing_ok=True)
    except Exception as exc:
        msg = f"SKIP [{tag}]: failed to write output zip: {exc}"
        if error_log:
            _exo_append_error_log(error_log, msg)
        return {"zip_path": str(zip_path), "status": "skipped_error", "top_dir": top,
                "output_zip": "", "rewritten_lines": 0, "detail": msg, "preview_conf": ""}
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    return {
        "zip_path": str(zip_path),
        "status": "processed",
        "top_dir": top,
        "output_zip": str(out_zip),
        "rewritten_lines": rewritten_lines,
        "detail": f"OK [{tag}] -> {out_zip} (conf from {top}/, {rewritten_lines} mount line(s) rewritten)",
        "preview_conf": "",
    }


def default_exo2romm_roots() -> list[str]:
    """The shipped eXoDOS/RomM defaults plus the operator's EXO2ROMM_ROOTS."""
    from .path_guard import env_roots
    return ["/data/eXoDOS", "/var/lib/romm/library"] + env_roots(os.environ, "EXO2ROMM_ROOTS")


def run_exo2romm(cfg: dict | None = None, *, allowed_roots=None) -> dict:
    """Preview or run eXo2romm repackaging over one or more eXoDOS zips/folders.

    Every path (eXoDOS folder, inputs, output, error log) must resolve inside
    `allowed_roots` -- the HTTP API passes the configured library, download,
    data and eXoDOS folders -- or, when none are given, the shipped defaults
    plus EXO2ROMM_ROOTS. An API client cannot read or write elsewhere.
    """
    from .path_guard import confined
    roots = list(allowed_roots) if allowed_roots is not None else default_exo2romm_roots()
    cfg = cfg if isinstance(cfg, dict) else {}
    dos_dir = Path(str(cfg.get("dos_dir") or DEFAULT_EXO2ROMM_PROFILE["dos_dir"]).strip()
                   or str(DEFAULT_EXO2ROMM_PROFILE["dos_dir"]))
    output_dir = Path(str(cfg.get("output_dir") or DEFAULT_EXO2ROMM_PROFILE["output_dir"]).strip()
                      or str(DEFAULT_EXO2ROMM_PROFILE["output_dir"]))
    err_raw = str(cfg.get("error_log") or "").strip()
    error_log = Path(err_raw) if err_raw else (output_dir / "eXo2romm-errors.log")
    raw_dry = cfg.get("dry_run")
    if raw_dry is None:
        dry_run = bool(DEFAULT_EXO2ROMM_PROFILE["dry_run"])
    elif isinstance(raw_dry, bool):
        dry_run = raw_dry
    else:
        return {
            "ok": False,
            "error": "dry_run must be a JSON boolean.",
            "credit": EXO2ROMM_CREDIT,
            "upstream_url": EXO2ROMM_UPSTREAM_URL,
        }

    raw_over = cfg.get("overwrite")
    if raw_over is None:
        overwrite = bool(DEFAULT_EXO2ROMM_PROFILE["overwrite"])
    elif isinstance(raw_over, bool):
        overwrite = raw_over
    else:
        return {
            "ok": False,
            "error": "overwrite must be a JSON boolean.",
            "credit": EXO2ROMM_CREDIT,
            "upstream_url": EXO2ROMM_UPSTREAM_URL,
        }

    raw_inputs = cfg.get("input_paths")
    if raw_inputs is None and cfg.get("input_path"):
        raw_inputs = [cfg.get("input_path")]
    if isinstance(raw_inputs, str):
        items = [part.strip() for part in re.split(r"[\r\n]+", raw_inputs) if part.strip()]
    elif isinstance(raw_inputs, list):
        items = [str(part or "").strip() for part in raw_inputs if str(part or "").strip()]
    else:
        items = []

    checked = {"dos_dir": str(dos_dir), "output_dir": str(output_dir), "error_log": str(error_log)}
    checked.update({f"input_paths[{i}]": item for i, item in enumerate(items)})
    safe: dict[str, str] = {}
    for label, value in checked.items():
        try:
            safe[label] = confined(value, roots)
        except ValueError:
            return {
                "ok": False,
                "error": (f"{label} must be inside a configured library, download or eXoDOS folder. "
                          "Add the folder to EXO2ROMM_ROOTS in the ROMarr service or container environment."),
                "credit": EXO2ROMM_CREDIT,
                "upstream_url": EXO2ROMM_UPSTREAM_URL,
            }
    dos_dir, output_dir, error_log = Path(safe["dos_dir"]), Path(safe["output_dir"]), Path(safe["error_log"])
    items = [safe[f"input_paths[{i}]"] for i in range(len(items))]

    if not items:
        return {
            "ok": False,
            "error": "input_paths is required (one or more .zip files or a folder containing eXoDOS .zip archives).",
            "credit": EXO2ROMM_CREDIT,
            "upstream_url": EXO2ROMM_UPSTREAM_URL,
        }

    zips: list[Path] = []
    dir_results: list[dict] = []
    for text in items:
        p = Path(text)
        if p.is_dir():
            try:
                found = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".zip")
                kept = []
                for f in found:
                    try:
                        kept.append(Path(confined(str(f), roots)))
                    except ValueError:
                        dir_results.append({
                            "zip_path": str(f), "status": "skipped_error", "top_dir": "",
                            "output_zip": "", "rewritten_lines": 0, "preview_conf": "",
                            "detail": f"SKIP [{f.name}]: links outside the allowed folders",
                        })
                found = kept
            except OSError as exc:
                msg = f"SKIP [{p.name or p}]: cannot list directory: {exc}"
                if error_log and not dry_run:
                    _exo_append_error_log(error_log, msg)
                dir_results.append({
                    "zip_path": str(p),
                    "status": "skipped_error",
                    "top_dir": "",
                    "output_zip": "",
                    "rewritten_lines": 0,
                    "detail": msg,
                    "preview_conf": "",
                })
                continue
            zips.extend(found)
        else:
            zips.append(p)

    if not zips and not dir_results:
        return {
            "ok": False,
            "error": "No .zip archives found in the provided input_paths.",
            "credit": EXO2ROMM_CREDIT,
            "upstream_url": EXO2ROMM_UPSTREAM_URL,
        }

    results = dir_results + [
        repackage_exo_zip(
            zp,
            dos_dir,
            output_dir,
            dry_run=dry_run,
            overwrite=overwrite,
            error_log=error_log,
        )
        for zp in zips
    ]
    processed = sum(1 for r in results if r["status"] in ("processed", "dry_run"))
    skipped = len(results) - processed
    clean = not any(r["status"] == "skipped_error" for r in results)
    batch_ok = any(r["status"] != "skipped_error" for r in results)
    payload: dict = {
        "ok": batch_ok,
        "clean": clean,
        "dry_run": dry_run,
        "processed": processed,
        "skipped": skipped,
        "summary": f"{processed} processed, {skipped} skipped",
        "dos_dir": str(dos_dir),
        "output_dir": str(output_dir),
        "error_log": str(error_log),
        "credit": EXO2ROMM_CREDIT,
        "inspired_note": EXO2ROMM_INSPIRED_NOTE,
        "upstream_url": EXO2ROMM_UPSTREAM_URL,
        "results": results,
    }
    if not batch_ok:
        payload["error"] = results[0]["detail"] if results else "No archives could be processed."
    return payload


def connect_forge_presets(presets: list[str] | tuple[str, ...], *, home: Path | None = None) -> dict:
    """Register one or more named self-hosted forge catalogs in ROM Hub (operator-triggered)."""
    from .catalogue import PRIVATE_FORGE_CATALOGS

    names = [str(p or "").strip().lower() for p in (presets or []) if str(p or "").strip()]
    if not names:
        return {"ok": False, "error": "choose at least one catalog preset", "sources": [], "errors": []}
    unknown = [n for n in names if n not in PRIVATE_FORGE_CATALOGS]
    if unknown:
        allowed = ", ".join(sorted(PRIVATE_FORGE_CATALOGS))
        return {"ok": False, "error": f"unknown catalog preset(s): {', '.join(unknown)} (available: {allowed})", "sources": [], "errors": []}
    if not available():
        return {"ok": False, "error": "ROM Hub is not available in this installation", "sources": [], "errors": []}
    root = Path(home or HOME)
    root.mkdir(parents=True, exist_ok=True)
    catalog_sources, _ = _import()
    existing = {s.name: s for s in catalog_sources.read_sources(root)}
    results = []
    errors = []
    for name in dict.fromkeys(names):
        url = PRIVATE_FORGE_CATALOGS[name]
        if name in existing:
            if name == "unofficial" and existing[name].location != url:
                errors.append("unofficial: an existing source uses a different URL; review it before connecting the preset")
                continue
            results.append({"name": name, "url": url, "status": "present"})
            continue
        try:
            catalog_sources.add_source(root, name, url)
            results.append({"name": name, "url": url, "status": "added"})
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return {"ok": not errors, "sources": results, "errors": errors, **({"error": "; ".join(errors)} if errors else {})}


def install_starter_pack(*, home: Path | None = None) -> dict:
    """Operator-triggered starter setup: connect git.romarr.app and install the 5 open-source starter plugins."""
    from . import preinstalled_plugins

    if not available():
        return {"ok": False, "error": "ROM Hub is not available in this installation", "results": {}}
    root = Path(home or HOME)
    forge = connect_forge_presets(["romarr"], home=root)
    outcomes = preinstalled_plugins.preinstall_defaults(home=root)
    failed = {k: v for k, v in outcomes.items() if str(v).startswith("failed:")}
    return {
        "ok": not failed and forge.get("ok", False),
        "sources": forge.get("sources", []),
        "results": outcomes,
        **({"error": "; ".join(f"{k}: {v}" for k, v in failed.items())} if failed else {}),
    }
