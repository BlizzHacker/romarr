"""The Health report: what is wrong with this install, in plain language.

Everything here *extends* what ROMarr already measures instead of measuring it
a second time: `status()` and `libraries_status()` for connected services,
`test_indexer()` for search sources, `scheduler.status()` for background jobs,
`hub` for plugins, the queue rows for stalled downloads, `selfupdate` and
`update_safety` for the update path. This module only reads those answers,
decides whether each one is a problem, and attaches an explanation and a fix.

Every finding has the same shape so a page, a script and a support request can
all use it:

    id           stable, e.g. "unreachable:client:abc" (also the dedupe key)
    category     services | credentials | versions | tools | plugins | jobs |
                 queue | disk | permissions | config | update
    severity     error (something is broken) | warning (will bite soon) |
                 info (worth knowing)
    title        one line
    explanation  what is happening and why it matters, with no jargon
    fix          what to do about it
    fixes        zero or more one-click actions (see health_fixes)
    detail       the raw message behind it, scrubbed of credentials

A check that itself fails becomes a finding rather than breaking the report:
the page that explains failures must not be the thing that fails.
"""

from __future__ import annotations

import copy
import errno
import logging
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from types import SimpleNamespace

from . import health_fixes as fixes
from . import romm_compat
from .support_bundle import scrub_text

log = logging.getLogger(__name__)

SEVERITIES = ("error", "warning", "info")
_RANK = {name: n for n, name in enumerate(SEVERITIES)}

#: Wall-clock budget for the probes that touch the network. A slow server must
#: show up as "did not answer in time", not as a Health page that never loads.
PROBE_DEADLINE_SECONDS = 25.0
LOW_DISK_ERROR_BYTES = 2 * 1024 ** 3
LOW_DISK_WARNING_BYTES = 10 * 1024 ** 3
#: A job that has not run for this many intervals has stopped being scheduled.
STALL_INTERVALS = 3
GIB = 1024 ** 3

#: Upstream versions ROMarr cannot work with, from what the code relies on.
#: qBittorrent 4.1 introduced the v2 Web API every call here uses.
UPSTREAM_FLOORS = {
    "qBittorrent": ((4, 1, 0), "the v2 Web API ROMarr talks to arrived in 4.1"),
}
_QBIT_VERSION = re.compile(r"qBittorrent v?(\d+(?:\.\d+){1,3})")

_AUTH_WORDS = re.compile(
    r"(?<![:/])\b(401|403|unauthori[sz]ed|forbidden|invalid (?:api )?key|"
    r"bad credentials|wrong password|login failed|authentication failed|"
    r"rejected (?:the )?(?:api key|username|password|credentials)|access denied)\b", re.I)
_CONFIG_WORDS = re.compile(
    r"\b(?:masked placeholder|unknown (?:indexer|client|library) type|"
    r"invalid (?:url|address|configuration)|(?:no|missing) (?:url|address|api key)|"
    r"(?:url|address|api key) (?:is required|not set)|no (?:clamav )?address set|"
    r"api key contains a line break|qbittorrent requires a login)\b", re.I)
_TIMEOUT_WORDS = re.compile(r"\b(?:time\s*out|timed\s*out|readtimeout|connecttimeout)\b", re.I)
_CAPABILITY_WORDS = re.compile(r"\b(?:not installed|not supported|executable not found|binary not found)\b", re.I)
_HTTP_FAILURE = re.compile(r"\bHTTP(?:Error)?[ :]+[45]\d\d\b", re.I)


def failure_kind(message: str) -> str:
    """Classify explicit setup, capability, authentication and transport evidence."""
    text = str(message or "")
    if _CONFIG_WORDS.search(text):
        return "config"
    if _CAPABILITY_WORDS.search(text):
        return "capability"
    if _AUTH_WORDS.search(text):
        return "credentials"
    if _TIMEOUT_WORDS.search(text):
        return "timeout"
    if _HTTP_FAILURE.search(text):
        return "response"
    return "unreachable"


def finding(fid: str, category: str, severity: str, title: str,
            explanation: str, fix: str, *, fixes_: list | tuple = (),
            detail: str = "") -> dict:
    """One finding, in the shared shape."""
    # Every displayed field is scrubbed: a service address typed with
    # credentials in it ends up in an explanation as readily as in a detail.
    return {"id": fid, "category": category, "severity": severity,
            "title": scrub_text(title), "explanation": scrub_text(explanation),
            "fix": scrub_text(fix), "fixes": list(fixes_),
            "detail": scrub_text(detail)}


def action(fid: str, label: str, *, destructive: bool = False,
           confirm: str = "") -> dict:
    """A one-click fix descriptor the page turns into a button."""
    out = {"id": fid, "label": label, "safe": not destructive,
           "destructive": destructive}
    if destructive:
        out["confirm"] = confirm
        out["requires_backup"] = True
    return out


def _retest(kind: str, ident: str) -> dict:
    return action(f"retest-{kind}:{ident}", "Test the connection again")


# --- probes (services and potentially remote storage) ------------------------

def _indexer_probes(service) -> dict:
    """Result of testing Prowlarr and every enabled direct indexer."""
    results = {}
    main = fixes.prowlarr_config(service)
    configured = service.store.list_items("indexers")
    if main:
        results["prowlarr"] = {**service.test_indexer(main), "tested_name": "Prowlarr"}
    for cfg in configured:
        if cfg.get("enable", True) and cfg.get("url"):
            results[str(cfg.get("id") or cfg.get("name") or cfg.get("url"))] = {
                **service.test_indexer(cfg),
                "tested_name": str(cfg.get("name") or cfg.get("type") or "An indexer"),
            }
    return {"results": results, "configured": bool(configured),
            "main_url": bool(service.store.settings.get("_prowlarr_url")),
            "has_key": bool(getattr(getattr(service.prowlarr, "_config", None), "api_key", ""))}


def _stalled_probe(service) -> list[str]:
    """Titles of grabs past the stall timeout that no client says is alive.

    Same rule the dead-download sweep applies: effective age (time spent
    queued or paused does not count) and the client's own word on whether the
    download is transferring or finished. When a client cannot say, the row is
    given the benefit of the doubt.
    """
    stall = _stall_minutes(service)
    if stall <= 0:
        return []
    now = datetime.now(timezone.utc)
    found = []
    for row in list(service.queue):
        if getattr(row, "state", "") != "grabbed":
            continue
        age = service._row_age_minutes(row, now)
        if age is None or age < stall:
            continue
        try:
            # A detached copy: the liveness check records "waiting in the
            # client's queue" on the row it is given, and a report must not
            # write to (or overwrite the sweep's writes on) the live queue.
            alive = service._download_liveness(copy.copy(row))
        except Exception:  # noqa: BLE001 - cannot tell, so do not accuse
            alive = None
        # Only an explicit "clients answered and it is not there" is a stall;
        # a client that could not be asked says nothing.
        if alive is False:
            found.append(str(getattr(row, "release", "")))
    return found


_inflight_lock = threading.Lock()


def run_probes(service, deadline: float = PROBE_DEADLINE_SECONDS) -> dict:
    """Run service and storage probes side by side under one deadline.

    Daemon threads rather than a pool: a probe stuck on a dead socket must not
    be able to hold the process open at shutdown. A probe that is still
    running from an earlier report keeps its slot, so reloading the page while
    a service hangs does not pile up blocked threads or repeat the call.
    """
    jobs = {
        "clients": service.download_clients,
        "libraries": service.libraries_status,
        "indexers": lambda: _indexer_probes(service),
        "ggrequestz": service.ggrequestz,
        "queue": lambda: _stalled_probe(service),
        "disk": lambda: _disk_findings(service),
        "storage": lambda: _storage_findings(service),
        "romm_versions": lambda: _romm_versions(service),
        "clamav": service.clamav_status,
        "backup": lambda: _backup_state(service),
        "capabilities": lambda: _capability_findings(service),
    }
    for name, check in CHECKS:
        if name in _INDEPENDENT_CHECKS:
            jobs[name] = lambda check=check: check(service, {})
    if getattr(service, "retroarch_nci", None):
        jobs["retroarch"] = service.retroarch_nci_status
    if getattr(service, "moonlight", None):
        jobs["moonlight"] = service.moonlight_status
    if any(getattr(c, "configured", False) and getattr(c, "protocol", "") == "browser"
           for c in getattr(service, "clients", [])):
        jobs["browser"] = service.browser_capability
    end = time.monotonic() + max(0.0, deadline)
    results: dict[str, tuple[float, dict]] = {}
    overlapping = set()

    def runner(name, fn):
        try:
            answer = {"value": fn()}
        except Exception as exc:  # noqa: BLE001 - reported as a finding
            answer = {"error": exc.__class__.__name__}
        results[name] = (time.monotonic(), answer)

    registry = service.__dict__.setdefault("_health_inflight", {})
    started = []
    for name, fn in jobs.items():
        with _inflight_lock:
            held = registry.get(name)
            if held is not None and held.is_alive():
                overlapping.add(name)
                continue
            if time.monotonic() >= end:
                continue
            thread = threading.Thread(target=runner, args=(name, fn), daemon=True,
                                      name=f"health-{name}")
            registry[name] = thread
            thread.start()
        started.append(thread)
    for thread in started:
        thread.join(max(0.0, end - time.monotonic()))
    # Do not accept a completion that arrived after this report's limit,
    # even if the thread finished while another result was being assembled.
    return {
        name: ({"timed_out": True, "overlapping": True} if name in overlapping else
               dict(results[name][1]) if name in results and results[name][0] <= end else
               {"timed_out": True})
        for name in jobs
    }


def _value(probes: dict, name: str):
    """The probe's answer, or None when it timed out or raised."""
    return (probes.get(name) or {}).get("value")


def _probe_problem(probes: dict, name: str, label: str) -> list[dict]:
    probe = probes.get(name) or {}
    if probe.get("timed_out"):
        return [finding(
            f"slow:{name}", "services", "warning", f"{label} took too long to check",
            ("A previous check is still running; its result is not part of this report."
             if probe.get("overlapping") else
             f"The {label.lower()} check did not finish within the health report time limit."),
            "Check that the service or storage is available, then check again.")]
    if probe.get("error"):
        return [finding(
            f"check-failed:{name}", "services", "warning", f"{label} could not be checked",
            "The check itself failed, so ROMarr cannot say whether the service is fine.",
            "Reload this page; if it keeps happening, download the support bundle.",
            detail=probe["error"])]
    return []


# --- services and credentials ----------------------------------------------

def _service_finding(kind: str, ident: str, name: str, message: str,
                     severity: str = "error", where: str = "") -> dict:
    """The right finding for a service that failed a test."""
    bad = failure_kind(message)
    area = {"client": "Settings → Download Clients", "library": "Settings → Libraries",
            "indexer": "Settings → Indexers"}.get(kind, "Settings")
    if bad == "credentials":
        return finding(
            f"credentials:{kind}:{ident}", "credentials", severity,
            f"{name} refused ROMarr's sign-in",
            f"ROMarr reached {name}, but sign-in or access was refused.",
            f"Open {area}, enter the current password or API key for {name}, "
            "save, and press Test.",
            fixes_=[_retest(kind, ident)], detail=message)
    if bad == "config":
        return finding(
            f"config:{kind}:{ident}", "config", severity, f"{name} needs configuration",
            "The configured connection is incomplete or invalid.",
            f"Review the settings under {area}, save, and test again.",
            fixes_=[_retest(kind, ident)], detail=message)
    if bad == "capability":
        return finding(
            f"capability:{kind}:{ident}", "tools", severity, f"{name} cannot run here",
            "A required capability for this configured connection is unavailable.",
            f"Review the installation and settings under {area}, then test again.",
            fixes_=[_retest(kind, ident)], detail=message)
    if bad == "timeout":
        return finding(
            f"timeout:{kind}:{ident}", "services", severity, f"{name} timed out",
            "The connection did not complete within its time limit.",
            f"Check service responsiveness and connectivity under {area}, then test again.",
            fixes_=[_retest(kind, ident)], detail=message)
    if bad == "response":
        return finding(
            f"response:{kind}:{ident}", "services", severity, f"{name} returned an error",
            "The connection returned an HTTP error, not a successful service check.",
            f"Review the service and its configured address under {area}, then test again.",
            fixes_=[_retest(kind, ident)], detail=message)
    return finding(
        f"unreachable:{kind}:{ident}", "services", severity,
        f"{name} is not answering",
        f"ROMarr could not get a reply from {name}{where}. It may be stopped, "
        "the address may have changed, or something is blocking the connection.",
        f"Start {name}, then check its address under {area}. If it runs in a "
        "container, make sure ROMarr can reach it by that address.",
        fixes_=[_retest(kind, ident)], detail=message)


def _check_clients(service, probes) -> list[dict]:
    out = _probe_problem(probes, "clients", "Download clients")
    for row in _value(probes, "clients") or []:
        ident = str(row.get("id") or row.get("name"))
        name = str(row.get("name") or "A download client")
        if not row.get("configured", True):
            continue
        if not row.get("ok"):
            out.append(_service_finding("client", ident, name, str(row.get("detail") or "")))
            continue
        match = _QBIT_VERSION.search(str(row.get("detail") or ""))
        floor = UPSTREAM_FLOORS.get("qBittorrent")
        if match and floor:
            have = tuple(int(p) for p in match.group(1).split("."))
            if have < floor[0]:
                want = ".".join(map(str, floor[0]))
                out.append(finding(
                    f"version:client:{ident}", "versions", "error",
                    f"{name} is too old for ROMarr",
                    f"{name} reports version {match.group(1)}, but ROMarr needs "
                    f"{want} or newer ({floor[1]}). Downloads will fail in confusing ways.",
                    f"Update qBittorrent to {want} or newer.",
                    fixes_=[_retest("client", ident)]))
    return out


def _check_libraries(service, probes) -> list[dict]:
    out = _probe_problem(probes, "libraries", "Libraries")
    for row in _value(probes, "libraries") or []:
        ident = str(row.get("id") or ("default" if row.get("is_default") else row.get("name")))
        name = str(row.get("name") or row.get("type") or "A library")
        severity = "error" if row.get("is_default") else "warning"
        if not row.get("ok"):
            out.append(_service_finding("library", ident, name, "", severity,
                                        f" at {row.get('url') or 'its address'}"))
        elif row.get("readable") is False:
            out.append(_service_finding(
                "library", ident, name, str(row.get("detail") or "cannot read games"),
                severity))
        if not row.get("path_exists", True):
            hint = str(row.get("path_hint") or "")
            out.append(finding(
                f"path-missing:library:{ident}", "config", severity,
                f"The {name} games folder does not exist",
                "ROMarr files imported games into this folder, and it is not there. "
                "Usually a drive or share was not mounted into this container, or the "
                "path was typed differently from how it is mounted.",
                hint or "Mount the folder, or correct the path under Settings → Libraries.",
                detail=str(row.get("path") or "")))
    return out


def _check_search_sources(service, probes) -> list[dict]:
    out = _probe_problem(probes, "indexers", "Search sources")
    context = _value(probes, "indexers")
    if context is None:
        return out
    results = context["results"]
    main_url, has_key = context["main_url"], context["has_key"]
    if main_url and not has_key:
        out.append(finding(
            "config:prowlarr-key", "config", "warning", "Prowlarr has an address but no API key",
            "ROMarr will not be able to search through Prowlarr without its API key.",
            "Copy the key from Prowlarr (Settings → General) into ROMarr's Indexers settings."))
    for ident, result in results.items():
        if result.get("ok"):
            continue
        name = result["tested_name"]
        out.append(_service_finding("indexer", ident, name, str(result.get("message") or "")))
    if not results and not context["configured"] and not main_url:
        out.append(finding(
            "config:no-search-source", "config", "info", "Nothing is set up to search with",
            "Without Prowlarr or an indexer ROMarr can only import files you add "
            "yourself; it cannot look for games.",
            "Add Prowlarr or an indexer under Settings → Indexers."))
    return out


def _check_other_services(service, probes) -> list[dict]:
    out = _probe_problem(probes, "ggrequestz", "GG Requestz")
    gg = _value(probes, "ggrequestz") or {}
    if gg.get("configured") and not gg.get("ok"):
        out.append(finding(
            "unreachable:ggrequestz", "services", "warning", "GG Requestz is not answering",
            "Requests made in GG Requestz will not reach ROMarr's downloader while "
            "it is unreachable from here.",
            "Check that GG Requestz is running and its address is right under "
            "Settings → Connections.", detail=str(gg.get("url") or "")))
    out.extend(_probe_problem(probes, "clamav", "Virus scanner"))
    clam = _value(probes, "clamav") or {}
    if clam.get("configured") and not clam.get("ok"):
        out.append(finding(
            "unreachable:clamav", "services", "warning", "The virus scanner is not answering",
            "Downloads are scanned before import and wait, unscanned, until the "
            "scanner answers. Nothing is imported in the meantime.",
            "Start the ClamAV daemon or correct its address in Settings → General.",
            detail=str(clam.get("problem") or "")))
    out.extend(_probe_problem(probes, "capabilities", "Configured capabilities"))
    out.extend(_value(probes, "capabilities") or [])
    for key, label in (("retroarch", "RetroArch"), ("moonlight", "Moonlight"),
                       ("browser", "Browser downloader")):
        if key not in probes:
            continue
        out.extend(_probe_problem(probes, key, label))
        row = _value(probes, key) or {}
        if row.get("configured") and not row.get("available" if key == "browser" else "ok"):
            out.append(finding(
                f"capability:{key}", "services", "warning", f"{label} is unavailable",
                "A configured capability could not be used during this check.",
                "Review the connection or installation, then check again.",
                detail=str(row.get("reason") or row.get("problem") or "")))
    return out


def _capability_findings(service) -> list[dict]:
    """Check only enabled scanner prerequisites and configured DAT coverage."""
    from . import scanners
    settings = service.store.settings
    env = getattr(service, "_env", {})
    out = []
    if settings.get("dat_path") or env.get("DAT_PATH"):
        dat = service.dats_status()
        if dat.get("loading") or not dat.get("loaded"):
            out.append(finding(
                "capability:dats", "config", "warning", "DAT verification is not ready",
                "The configured DATs are still loading or none could be loaded.",
                "Check the DAT path and loading status in Settings."))
    if settings.get("scanner_defender_enabled") and not scanners.defender_path():
        out.append(finding(
            "capability:defender", "tools", "warning", "Microsoft Defender is unavailable",
            "A configured scanner cannot run on this host.",
            "Install or enable the scanner on a supported host, or review scanner settings."))
    for key, label, configured in (
        ("mwm", "MWM", bool(settings.get("scanner_mwm_url") and env.get("ROMARR_MWM_TOKEN"))),
        ("vt", "VirusTotal", bool(env.get("ROMARR_VIRUSTOTAL_API_KEY"))),
    ):
        if settings.get(f"scanner_{key}_enabled") and not configured:
            out.append(finding(
                f"config:scanner:{key}", "config", "warning", f"{label} scanner needs configuration",
                "An enabled scanner is missing its connection settings or credential.",
                "Review the scanner configuration before importing files."))
    return out


def _check_metadata(service, _probes) -> list[dict]:
    from .metadata import PROVIDERS
    out = []
    for cfg in service.store.list_items("metadata_providers"):
        if not cfg.get("enable", True):
            continue
        spec = PROVIDERS.get(str(cfg.get("type") or "").lower())
        ident = str(cfg.get("id") or cfg.get("type"))
        if spec is None:
            out.append(finding(
                f"config:metadata:{ident}", "config", "warning",
                f"Unknown metadata provider \"{cfg.get('type')}\"",
                "A provider of a kind this version does not know is switched on, so "
                "it is skipped when naming games and fetching covers.",
                "Remove it under Settings → Metadata."))
            continue
        ready = spec.get("ready")
        if ready and not ready(cfg):
            label = spec.get("label", cfg.get("type"))
            out.append(finding(
                f"credentials:metadata:{ident}", "credentials", "warning",
                f"{label} is switched on but has no credentials",
                f"{label}: {spec.get('needs', 'a required field is empty')}. Games will "
                "be named from file names only, with no cover art from it.",
                "Enter the credentials under Settings → Metadata, or switch it off.",
                fixes_=[action(f"retest-metadata:{ident}", "Test the provider")]))
    return out


# --- tools -------------------------------------------------------------------

def _tool_path(name: str) -> str:
    """Where a helper program is, or ''. Wrapped so tests can pin the answer."""
    if name == "bsdtar":
        from .app import _archive_tool_path
        return _archive_tool_path()
    return shutil.which(name) or ""


def _check_tools(service, _probes) -> list[dict]:
    """Report absent archive readers only for actual blocked imports."""
    from .library import rar_tool

    out = []
    failures = [str(getattr(row, "detail", "") or "") for row in list(service.queue)
                if getattr(row, "state", "") == "import-failed"
                and not getattr(row, "release_fault", False)]
    if not failures:
        return out
    lacks_bsdtar = not _tool_path("bsdtar")
    blocked_7z = lacks_bsdtar and any(
        "bsdtar is not installed" in message.lower() for message in failures)
    blocked_rar = any(
        "bsdtar reads one part at a time, so it cannot join them" in message.lower()
        or (lacks_bsdtar and "no tool that reads rar is installed" in message.lower())
        for message in failures) and rar_tool() is None
    if blocked_7z:
        out.append(finding(
            "tool:bsdtar", "tools", "warning", "Archive reader required",
            "An import needs libarchive to read its archive (such as 7z).",
            "Install libarchive-tools or use a supported ROMarr image, then retry the import."))
    if blocked_rar:
        out.append(finding(
            "tool:rar-blocked", "tools", "warning", "RAR reader required",
            "An import needs a compatible RAR reader that is not available.",
            "Install 7-Zip with RAR support or unar, restart ROMarr, then retry the import."))
    return out


# --- plugins -----------------------------------------------------------------

def _check_plugins(service, _probes) -> list[dict]:
    from . import hub
    out = []
    if not hub.available():
        return out
    try:
        confined, why = hub.sandbox_state()
    except Exception as exc:  # noqa: BLE001
        confined, why = None, ""
        out.append(finding(
            "plugins:sandbox-unknown", "plugins", "warning", "Plugin confinement could not be checked",
            "ROMarr could not determine whether plugins are confined.",
            "Check Hub availability and try again.", detail=exc.__class__.__name__))
    if confined is False:
        out.append(finding(
            "plugins:unconfined", "plugins", "warning", "Plugins are not confined",
            "Plugins run as ordinary programs here instead of inside the Hub's "
            "sandbox, so a faulty or malicious plugin could touch things it should not.",
            "Install `pyseccomp` on Linux so the sandbox can start.", detail=why))
    try:
        catalogue = hub.plugins()
    except Exception as exc:  # noqa: BLE001
        return out + [finding(
            "plugins:unreadable", "plugins", "warning", "The plugin list could not be read",
            "ROMarr could not ask the Hub which plugins are installed.",
            "Reload; if it persists, reinstall the Hub from the Plugins page.",
            detail=exc.__class__.__name__)]
    if catalogue.get("error"):
        out.append(finding(
            "plugins:catalogue", "plugins", "warning", "The plugin catalogue is unavailable",
            "ROMarr could not read the list of available plugins, so installs and "
            "updates from it will not work.",
            "Check the Hub is installed (Plugins page) and try again.",
            detail=str(catalogue["error"])))
    for item in catalogue.get("items", []):
        if not item.get("installed"):
            continue
        broken = item.get("error") or item.get("broken")
        if broken:
            slug = str(item.get("slug") or item.get("name"))
            out.append(finding(
                f"plugin:{slug}", "plugins", "warning", f"The plugin \"{slug}\" is broken",
                "This plugin is installed but reports an error, so whatever it adds "
                "(search sources, downloaders, metadata) is unavailable.",
                "Open Plugins, update or reinstall it; remove it if it keeps failing.",
                detail=str(broken)))
    return out


# --- background jobs and queue ----------------------------------------------

def _parse_iso(stamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _check_jobs(service, _probes) -> list[dict]:
    out = []
    scheduler = service.scheduler
    thread = getattr(scheduler, "_thread", None)
    if thread is not None and not thread.is_alive():
        out.append(finding(
            "jobs:scheduler-dead", "jobs", "error", "Background tasks have stopped",
            "The scheduler thread that runs searches, imports and updates has "
            "exited, so nothing scheduled will happen until ROMarr restarts.",
            "Restart ROMarr. If it happens again, download the support bundle."))
    now = datetime.now(timezone.utc)
    for job in scheduler.status():
        name = job["name"]
        retry = [action(f"retry-task:{name}", "Run it now")]
        if job.get("last_error"):
            out.append(finding(
                f"job-failed:{name}", "jobs", "warning", f"\"{job['label']}\" failed last time",
                "A scheduled task raised an error on its most recent run, so the "
                "work it does (see its name) is not being done.",
                "Run it again; if it fails again the message below says why.",
                fixes_=retry, detail=job["last_error"]))
            continue
        seconds = job.get("interval_seconds") or 0
        ran = _parse_iso(job.get("last_run", ""))
        if seconds > 0 and ran is not None:
            lateness = (now - ran).total_seconds()
            if lateness > max(seconds * STALL_INTERVALS, seconds + 3600):
                out.append(finding(
                    f"job-stalled:{name}", "jobs", "warning",
                    f"\"{job['label']}\" has not run on schedule",
                    f"It should run every {max(1, seconds // 60)} minutes but last "
                    f"ran {int(lateness // 3600)} hours ago. Another long task may "
                    "be holding the scheduler.",
                    "Run it now; if it never recovers, restart ROMarr.", fixes_=retry))
    return out


def _stall_minutes(service) -> int:
    try:
        return int(service.store.settings.get("stalled_timeout_minutes") or 0)
    except (TypeError, ValueError):
        return 0


def _check_queue(service, probes) -> list[dict]:
    out = _probe_problem(probes, "queue", "Download activity")
    stalled = _value(probes, "queue") or []
    failed = sum(1 for item in list(service.queue)
                 if getattr(item, "state", "") == "failed")
    if stalled:
        out.append(finding(
            "queue:stalled", "queue", "warning", f"{len(stalled)} download(s) have stalled",
            f"{len(stalled)} grab(s) have made no progress for more than "
            f"{_stall_minutes(service)} minutes and their download client does not "
            "report them as transferring or finished. The source is probably gone "
            "(no seeders, dead link).",
            "Run the dead-download sweep: it retires them and grabs the next best release.",
            fixes_=[action("retry-task:FailedDownloads", "Retire dead downloads and re-grab")],
            detail=", ".join(stalled[:3])))
    if failed >= 5:
        out.append(finding(
            "queue:failures", "queue", "info", f"{failed} downloads failed",
            "Several downloads failed. One bad release is normal; many at once "
            "usually means a download client or indexer problem.",
            "Check the download clients above, then look at the History page."))
    return out


# --- disk, permissions, configuration ---------------------------------------

def _free_bytes(path: Path) -> tuple[int, int] | None:
    """(free, total) for the filesystem holding `path`, or None."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None
    return usage.free, usage.total


def _read_probe(path: Path) -> OSError | None:
    """Check that the current process can enumerate a directory."""
    try:
        with os.scandir(path) as entries:
            next(entries, None)
    except OSError as exc:
        return exc
    return None


def _write_probe(path: Path) -> OSError | None:
    """Check create, write and cleanup using the running process's identity."""
    try:
        # Exclusive, randomly named and automatically deleted on close. OS
        # access bits and NFS ACCESS responses can disagree with real writes.
        with NamedTemporaryFile(prefix=".romarr-health-", dir=path) as probe:
            probe.write(b"\0")
    except OSError as exc:
        return exc
    return None


def _valid_mapping(entry) -> bool:
    """Validate using the importer's separator trimming, rejecting root-only destinations.

    The importer currently drops POSIX root-only destinations and makes a
    drive root drive-relative. Do not claim those mappings are usable or
    perform a write probe at a destination the importer would not use.
    """
    return (isinstance(entry, dict)
            and isinstance(entry.get("remote"), str)
            and bool(entry["remote"].strip().rstrip("/\\"))
            and isinstance(entry.get("local"), str)
            and Path(entry["local"].rstrip("/\\")).is_absolute())


def _mapping_prefix(entry, raw: str) -> bool:
    """Match whole remote path components rather than an arbitrary prefix."""
    remote = entry["remote"].rstrip("/\\")
    return raw == remote or raw.startswith((remote + "/", remote + "\\"))


def _download_probe_path(service, row: dict) -> Path:
    """Resolve a configured local download folder without escaping a mapped root."""
    raw = row.get("save_path")
    if not isinstance(raw, str) or not raw:
        raise ValueError("Invalid save path")
    remote, local = row.get("remote_path"), row.get("local_path")
    # Per-client settings are stripped by _path_mappings_for; global
    # destinations keep the spelling passed to the importer's resolver.
    override = {"remote": remote.strip() if isinstance(remote, str) else remote,
                "local": local.strip() if isinstance(local, str) else local}
    if (remote not in (None, "") or local not in (None, "")) and not _valid_mapping(override):
        raise ValueError("Invalid client path mapping")
    client = next((c for c in getattr(service, "clients", [])
                   if getattr(c, "romarr_id", None) == str(row.get("id") or "")),
                  SimpleNamespace(romarr_path_mapping=override))
    mappings = service._path_mappings_for(client, raw)
    valid = [entry for entry in mappings if _valid_mapping(entry)]
    matches = [entry for entry in valid if _mapping_prefix(entry, raw)]
    global_maps = service.store.settings.get("remote_path_mappings")
    if global_maps is not None and not isinstance(global_maps, list):
        raise ValueError("Invalid global path mappings")
    # A malformed matching mapping could have overridden another candidate.
    for entry in mappings:
        if not _valid_mapping(entry) and (not isinstance(entry, dict)
                or not isinstance(entry.get("remote"), str)
                or not entry["remote"].rstrip("/\\")
                or _mapping_prefix(entry, raw)):
            raise ValueError("Invalid relevant path mapping")
    if not matches:
        path = Path(raw)
        if not path.is_absolute():
            raise ValueError("Download folder is not local")
        return path
    chosen = max(matches, key=lambda entry: len(entry["remote"].rstrip("/\\")))
    remote = chosen["remote"].rstrip("/\\")
    root = Path(chosen["local"].rstrip("/\\")).resolve()
    rest = raw[len(remote):].lstrip("/\\")
    if ".." in rest.replace("\\", "/").split("/") or PureWindowsPath(rest).drive:
        raise ValueError("Mapped path escapes its configured root")
    if not remote.startswith("/") and "\\" in rest:
        rest = rest.replace("\\", "/")
    target = (root / rest).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Mapped path escapes its configured root")
    return target


def _watched_paths(service) -> dict[str, Path | None]:
    """Return local folders and explicit unverified paths, never a remote guess."""
    paths: dict[str, Path | None] = {"the data folder": Path(service.store.path).parent}
    for n, (cfg, _b) in enumerate(getattr(service, "game_libraries", []) or [], 1):
        try:
            paths[f"library {n}"] = Path(service.library_root(cfg))
        except (OSError, TypeError, ValueError):
            paths[f"library {n}"] = None
    for n, row in enumerate(service.store.list_items("download_clients"), 1):
        if row.get("enable", True) and row.get("save_path"):
            label = f"download folder {n}"
            try:
                paths[label] = _download_probe_path(service, row)
            except (OSError, RuntimeError, TypeError, ValueError):
                paths[label] = None
    extra = service.store.settings.get("decompress_path")
    if extra:
        paths["the decompress folder"] = Path(str(extra))
    return paths


def _disk_findings(service) -> list[dict]:
    """Check filesystem capacity independently of the write operations."""
    out, seen = [], set()
    threshold = LOW_DISK_WARNING_BYTES
    for label, path in _watched_paths(service).items():
        slug = re.sub(r"\W+", "-", label).strip("-")
        if path is None:
            continue
        usage = _free_bytes(path)
        if usage is None:
            out.append(finding(
                f"disk:unavailable:{slug}", "disk", "warning", f"Free space for {label} could not be checked",
                "ROMarr could not determine available space for this folder.",
                "Check the folder and its mount, then check again."))
        else:
            try:
                device = os.stat(path if path.exists() else path.parent).st_dev
            except OSError:
                device = path
            if device not in seen:
                seen.add(device)
                free, total = usage
                if free < threshold:
                    bad = free < LOW_DISK_ERROR_BYTES
                    out.append(finding(
                        f"disk:{slug}", "disk", "error" if bad else "warning",
                        f"Low disk space for {label}",
                        f"Only {free / GIB:.1f} GB of {total / GIB:.0f} GB is free "
                        f"where {label} lives. When it runs out, downloads and "
                        "imports fail partway and can leave half-written files.",
                        "Free some space or move the folder to a larger drive."))
    return out


def _storage_findings(service) -> list[dict]:
    """Check directory reads and writes for the configured folders."""
    out = []
    checked: dict[Path, tuple[OSError | None, OSError | None]] = {}
    for label, path in _watched_paths(service).items():
        slug = re.sub(r"\W+", "-", label).strip("-")
        if path is None:
            out.append(finding(
                f"storage:mapping:{slug}", "config", "warning", f"{label} could not be checked",
                "ROMarr could not safely resolve the configured local folder.",
                "Check the local path or remote path mapping, then check again."))
            continue
        if path not in checked:
            read_error = _read_probe(path)
            write_error = _write_probe(path)
            checked[path] = (read_error, write_error)
        read_error, error = checked[path]
        if isinstance(read_error, PermissionError):
            out.append(finding(
                f"permission:read:{slug}", "permissions", "error",
                f"ROMarr cannot list files in {label}",
                f"The operating system refused to enumerate {label}. ROMarr needs to list files when scanning folders.",
                "Give the ROMarr account read and traverse access to the directory and its parents.",
                detail=str(path)))
        elif read_error is not None and not isinstance(read_error, FileNotFoundError) and error is None:
            out.append(finding(
                f"storage:read-check:{slug}", "disk", "warning",
                f"ROMarr could not verify directory reads in {label}",
                "The directory could not be opened for listing.",
                "Check that the path is a folder and that its mount is available.",
                detail=str(path)))
        if isinstance(read_error, FileNotFoundError) or isinstance(error, FileNotFoundError):
            out.append(finding(
                f"storage:missing:{slug}", "disk", "warning", f"{label} was not found",
                "ROMarr could not check the configured folder because it does not exist.",
                "Verify the folder or mounted share, then check again."))
        if error is None or isinstance(error, FileNotFoundError):
            continue
        detail = str(path)
        if error.strerror:
            detail += f" ({error.strerror})"
        if isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            out.append(finding(
                f"permission:{slug}", "permissions", "error",
                f"ROMarr cannot write to {label}",
                f"The operating system refused to create, write, or remove a test file in {label}.",
                "Give the ROMarr account write access and check that the volume or share is mounted read/write.",
                detail=detail))
        else:
            out.append(finding(
                f"storage:write-check:{slug}", "disk", "warning",
                f"ROMarr could not verify writes to {label}",
                f"The test file operation in {label} failed.",
                "Check that the path is a folder, inspect the available space and verify the mount is healthy.",
                detail=detail))
    return out


def _check_disk_and_permissions(_service, probes) -> list[dict]:
    """Render the bounded storage check alongside the other health findings."""
    return (_probe_problem(probes, "disk", "Free disk space") + (_value(probes, "disk") or [])
            + _probe_problem(probes, "storage", "Storage folders") + (_value(probes, "storage") or []))


_URL = re.compile(r"^https?://[^\s/]+", re.I)


def _check_config(service, _probes) -> list[dict]:
    out = []
    for key, label in (("download_clients", "download client"), ("indexers", "indexer"),
                       ("libraries", "library")):
        ids = []
        for cfg in service.store.list_items(key):
            ident = str(cfg.get("id") or cfg.get("name") or "")
            ids.append(ident)
            url = str(cfg.get("url") or "").strip()
            if cfg.get("enable", True) and url and not _URL.match(url):
                out.append(finding(
                    f"config:url:{key}:{ident}", "config", "error",
                    f"A {label} has an address that is not a web address",
                    f"The address \"{scrub_text(url)}\" does not start with http:// or "
                    "https://, so ROMarr cannot connect to it.",
                    f"Correct the address under Settings → {label.title()}s."))
        dup = {i for i in ids if i and ids.count(i) > 1}
        for ident in sorted(dup):
            out.append(finding(
                f"config:duplicate:{key}:{ident}", "config", "warning",
                f"Two {label}s share the same id",
                "Settings that share an id overwrite each other when saved.",
                f"Delete one of the {label}s and add it again."))
    mappings = service.store.settings.get("remote_path_mappings")
    if mappings is not None and (not isinstance(mappings, list)
                                 or any(not _valid_mapping(entry) for entry in mappings)):
        out.append(finding(
            "config:remote-path-mappings", "config", "warning", "Remote path mapping is invalid",
            "One or more configured remote paths lack a valid local destination.",
            "Review remote path mappings under Settings → Media Management."))
    if _stall_minutes(service) < 0:
        out.append(finding(
            "config:stall-timeout", "config", "warning", "The stalled-download timeout is negative",
            "A negative timeout is treated as off, so dead downloads are never retired.",
            "Set it to a positive number of minutes under Settings → Media Management."))
    return out


# --- update path --------------------------------------------------------------

def _check_update_path(service, _probes) -> list[dict]:
    from . import selfupdate, update_safety
    out = []
    env = selfupdate.detect()
    if env.kind == "none":
        out.append(finding(
            "update:unknown-install", "update", "info", "ROMarr cannot tell how it was installed",
            f"{env.detail}. The Update page can show new versions but cannot apply them.",
            "Update the way you installed it (package, image or app store)."))
        return out
    if env.kind != "git":
        return out
    missing = [t for t in ("git", "systemctl", "systemd-run") if not shutil.which(t)]
    if missing:
        out.append(finding(
            "update:tools", "update", "warning", "In-app updates are not possible here",
            f"The update worker needs {', '.join(missing)}, which is not installed, "
            "so ROMarr can check for versions but not install them.",
            "Install the missing tools, or update by pulling the repository yourself."))
    lock = fixes.update_lock_dir(service, env)
    state = fixes.inspect_update_lock(lock)
    kind = state["state"]
    if kind == "stale":
        out.append(finding(
            "update:stale-lock", "update", "error", "A stuck update lock is blocking updates",
            "A previous update started but never handed off to its worker, so it "
            "left an empty lock behind. Every later update is refused while it exists. "
            "It is provably stale: nothing is running and nothing is in it.",
            "Clear it. This is safe.",
            fixes_=[action("clear-update-lock", "Clear the stale lock")]))
    elif kind == "recovery":
        out.append(finding(
            "update:needs-recovery", "update", "error", "A failed update needs a look",
            "An update worker claimed the lock and then stopped without finishing. "
            "The updater keeps the lock on purpose after a failure so the checkout "
            "can be inspected first. ROMarr will not update again until it is released.",
            "Read the update log (Update page). If the checkout is healthy, back up "
            "your settings and release the lock.",
            fixes_=[action("create-backup", "Back up settings"),
                    action("release-update-lock", "Release the lock",
                           destructive=True,
                           confirm="Release the update lock after a failed update? "
                                   "Only do this once you have read the update log.")],
            detail=str(state.get("reason") or "")))
    if kind == "unknown":
        out.append(finding(
            "update:lock-unknown", "update", "warning", "ROMarr cannot tell whether an update is running",
            "An update lock exists and ROMarr could not ask the service manager "
            "whether its worker is alive. Nothing was changed. It will not offer "
            "to release the lock until it can be sure the worker is gone.",
            "Check `systemctl list-units 'romarr-selfupdate-*'`, then reload this page."))
    try:
        text = update_safety.read_log(env, 40)
    except Exception:  # noqa: BLE001
        text = ""
    if "RECOVERY REQUIRED" in text and kind != "recovery":
        out.append(finding(
            "update:last-failed", "update", "warning", "The last update did not finish cleanly",
            "The update log says recovery was required. The running code may be "
            "the old version or a partly rolled-back one.",
            "Open the Update page and read the log before updating again."))
    return out


# --- orphaned folders ---------------------------------------------------------

# Names every OS, NAS and sync tool drops into a share; never a platform.
_SYSTEM_DIRS = {"lost+found", "$recycle.bin", "system volume information",
                "#recycle", "#snapshot", "@eadir", "@recycle", "@tmp", ".trash",
                "recycle bin", "bios", "saves", "states", "screenshots"}
ORPHAN_LIST_LIMIT = 10
ORPHAN_SCAN_LIMIT = 2000
STALE_STAGING_SECONDS = 6 * 3600


def _known_platform_folders(service, cfg: dict) -> set[str]:
    """Folder names in a library root that ROMarr maps to a platform."""
    from .platforms import PLATFORMS, romm_fs_slug
    names = set()
    for plat in PLATFORMS:
        names.add(plat.slug.lower())
        names.add(romm_fs_slug(plat.slug).lower())
    try:
        custom = service.platform_folders(cfg) or {}
    except Exception:  # noqa: BLE001 - a broken override must not hide the rest
        custom = {}
    names.update(str(v).strip().strip("/").lower() for v in custom.values() if v)
    return names


def _listing(path: Path, limit: int) -> list[os.DirEntry]:
    """Up to `limit` directory entries, or none when the folder cannot be read."""
    out = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                out.append(entry)
                if len(out) >= limit:
                    break
    except OSError:
        return []
    return out


def orphan_folders(service, *, now: float | None = None) -> dict:
    """Folders in the libraries that nothing in ROMarr owns.

    Two kinds, both read-only and bounded to two directory levels:

    * `unmapped`: a top-level folder of a library that names no platform,
      neither by slug, RomM folder name, platform name or alias, nor by a
      `platform_folders` override. Games in it are never scanned, matched or
      upgraded, and RomM shows them under an unknown platform or not at all.
    * `staging`: an import's private `.romarr-import-*` folder left behind in a
      platform folder by a crash or a killed container, older than six hours.
      It holds bytes that were never published.
    """
    from .platforms import resolve
    now = time.time() if now is None else now
    unmapped: list[dict] = []
    staging: list[dict] = []
    # Stages a repack unpack still owns: running, finished and waiting for a
    # sweep, or being scanned and imported by one. Those are not interrupted
    # imports.
    owned = getattr(service, "_unpack_owned_stages", None)
    live = owned() if callable(owned) else set()
    for cfg, _backend in getattr(service, "game_libraries", []) or []:
        try:
            root = Path(service.library_root(cfg))
        except Exception:  # noqa: BLE001
            continue
        if not root.is_dir():
            continue
        known = _known_platform_folders(service, cfg)
        for entry in _listing(root, ORPHAN_SCAN_LIMIT):
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            low = name.lower()
            if low.startswith(".") or low in _SYSTEM_DIRS:
                continue
            if low in known or resolve(name) is not None:
                for sub in (Path(entry.path), Path(entry.path) / "roms"):
                    for child in _listing(sub, ORPHAN_SCAN_LIMIT):
                        if not child.name.startswith(".romarr-import-"):
                            continue
                        if str(Path(child.path)) in live:
                            continue  # a repack unpack still owns it
                        try:
                            age = now - child.stat(follow_symlinks=False).st_mtime
                        except OSError:
                            continue
                        if age < STALE_STAGING_SECONDS:
                            continue
                        # A folder holding only `.nfs*` / `.fuse_hidden*`
                        # leftovers is a finished import whose staged copy
                        # the filesystem was still releasing (#547). Those
                        # bytes were published, so remove it quietly rather
                        # than report an interrupted import.
                        from .library import only_releasing_files, remove_staging
                        if (only_releasing_files(Path(child.path))
                                and remove_staging(Path(child.path), attempts=1)):
                            continue
                        staging.append({"path": str(Path(child.path)),
                                        "hours": int(age // 3600)})
                continue
            unmapped.append({"path": str(Path(entry.path)), "name": name})
    unmapped.sort(key=lambda r: r["path"].lower())
    staging.sort(key=lambda r: r["path"].lower())
    return {"unmapped": unmapped, "staging": staging}


def _check_orphans(service, _probes) -> list[dict]:
    """Report unmapped library folders and abandoned import staging folders."""
    found = orphan_folders(service)
    out = []
    unmapped, staging = found["unmapped"], found["staging"]
    if unmapped:
        shown = unmapped[:ORPHAN_LIST_LIMIT]
        more = len(unmapped) - len(shown)
        detail = "\n".join(r["path"] for r in shown) + (f"\n... and {more} more" if more else "")
        out.append(finding(
            "orphans:unmapped", "libraries", "warning",
            f"{len(unmapped)} library folder{'s' if len(unmapped) != 1 else ''} "
            "match no platform",
            "These top-level folders do not name a platform ROMarr knows, so the games "
            "in them are never scanned, verified or upgraded, and RomM may not show them.",
            "Rename each folder to its platform (for example `snes`), or map it under "
            "Platform folder overrides under Settings → Media Management.",
            detail=detail))
    if staging:
        shown = staging[:ORPHAN_LIST_LIMIT]
        more = len(staging) - len(shown)
        detail = "\n".join(f"{r['path']} ({r['hours']} h old)" for r in shown) + (
            f"\n... and {more} more" if more else "")
        out.append(finding(
            "orphans:staging", "disk", "warning",
            f"{len(staging)} interrupted import{'s' if len(staging) != 1 else ''} "
            "left files behind",
            "An import stages files in a hidden `.romarr-import-` folder and removes it "
            "when it finishes. These were left by an import that was stopped partway, "
            "so they hold space and were never added to the library.",
            "Delete the listed folders once no import is running. Nothing in them was "
            "published to the library.",
            detail=detail))
    return out


def _romm_versions(service) -> list[dict]:
    """The version each connected RomM library reports, one unauthenticated call each."""
    out = []
    for cfg, backend in list(getattr(service, "game_libraries", []) or []):
        ask = getattr(backend, "server_version", None)
        if not callable(ask):
            continue  # not a RomM library
        name = cfg.get("name") or getattr(backend, "name", "") or "RomM"
        out.append({"id": str(cfg.get("id") or name), "name": name, "version": ask()})
    return out


def _check_romm_version(_service, probes) -> list[dict]:
    """Say when a RomM library runs a release ROMarr was not proved against.

    RomM ships alpha, beta and stable builds often; the romm-compat workflow
    tests each one and records the results in romarr/romm_compat.json.
    """
    out = _probe_problem(probes, "romm_versions", "RomM versions")
    for row in _value(probes, "romm_versions") or []:
        seen = romm_compat.assess(row.get("version") or "")
        version, name, ident = seen["version"], row["name"], row["id"]
        status = seen["status"]
        if status == "too_old":
            out.append(finding(
                f"romm-version:{ident}", "services", "warning",
                f"{name} runs RomM {version}, older than ROMarr supports",
                f"ROMarr is tested with RomM {seen['minimum']} and newer. Older RomM "
                "refuses the library scans ROMarr requests after an import, so new "
                "games can sit unseen until RomM's own schedule finds them.",
                f"Update RomM to {seen['tested_stable'] or seen['minimum']} or newer.",
                detail=version))
        elif status == "broken":
            out.append(finding(
                f"romm-version:{ident}", "services", "warning",
                f"RomM {version} is known to break part of ROMarr",
                f"ROMarr's RomM checks failed against {version}, so some features "
                f"that use {name} may not work until ROMarr catches up.",
                f"Stay on RomM {seen['tested_stable']} if you can, or update ROMarr "
                "once a release says it supports this RomM version.",
                detail=version))
        elif status in ("newer", "prerelease"):
            kind = "a pre-release" if status == "prerelease" else "a newer release"
            out.append(finding(
                f"romm-version:{ident}", "services", "info",
                f"{name} runs RomM {version}, not yet tested with ROMarr",
                f"RomM {version} is {kind} than ROMarr was last proved against "
                f"(RomM {seen['tested_stable'] or 'unknown'}). It will most likely work.",
                "Nothing to do unless something RomM-related misbehaves; if it does, "
                f"RomM {seen['tested_stable']} is the last version ROMarr was tested with.",
                detail=version))
    return out


_INDEPENDENT_CHECKS = {
    "metadata", "tools", "plugins", "jobs", "config", "update", "orphans",
}
_INCOMPLETE_PREFIXES = ("slow:", "check-failed:")

CHECKS = (
    ("clients", _check_clients), ("libraries", _check_libraries),
    ("search", _check_search_sources), ("services", _check_other_services),
    ("metadata", _check_metadata), ("tools", _check_tools),
    ("plugins", _check_plugins), ("jobs", _check_jobs), ("queue", _check_queue),
    ("disk", _check_disk_and_permissions), ("config", _check_config),
    ("update", _check_update_path), ("orphans", _check_orphans),
    ("romm", _check_romm_version),
)


def build_report(service, *, deadline: float = PROBE_DEADLINE_SECONDS) -> dict:
    """Run every check and return the report."""
    started = time.monotonic()
    probes = run_probes(service, deadline)
    found: list[dict] = []
    completed = 0
    for name, check in CHECKS:
        try:
            if name in _INDEPENDENT_CHECKS:
                rows = _probe_problem(probes, name, name.title()) + (_value(probes, name) or [])
            else:
                rows = check(service, probes)
            found.extend(rows)
            if not any(row["id"].startswith(_INCOMPLETE_PREFIXES) for row in rows):
                completed += 1
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the rest
            log.warning("health check %s failed: %s", name, exc.__class__.__name__)
            found.append(finding(
                f"check-failed:{name}", "config", "warning", f"The {name} check could not run",
                "ROMarr's own check for this area crashed, so it cannot say whether "
                "everything is fine there.",
                "Download the support bundle and report it.", detail=exc.__class__.__name__))
    found.extend(_probe_problem(probes, "backup", "Backup status"))
    backup = _value(probes, "backup")
    if backup is None:
        backup = {"exists": None, "age_seconds": None, "fresh": None}
    found.sort(key=lambda f: (_RANK[f["severity"]], f["category"], f["id"]))
    counts = {s: sum(1 for f in found if f["severity"] == s) for s in SEVERITIES}
    status = "error" if counts["error"] else "warning" if counts["warning"] else "ok"
    from .version import VERSION
    return {
        "status": status,
        "summary": _summary(status, counts),
        "counts": counts,
        "findings": found,
        "checks_run": completed,
        "checks_total": len(CHECKS),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "took_seconds": round(time.monotonic() - started, 2),
        "version": VERSION,
        "python": sys.version.split()[0],
        "backup": backup,
    }


def _backup_state(service) -> dict:
    age = fixes.backup_age_seconds(service, raise_on_error=True)
    return {"exists": age is not None,
            "age_seconds": None if age is None else int(age),
            "fresh": age is not None and age <= fixes.BACKUP_MAX_AGE_SECONDS}


def _summary(status: str, counts: dict) -> str:
    if status == "ok":
        return "Everything ROMarr can check looks healthy."
    parts = []
    if counts["error"]:
        parts.append(f"{counts['error']} problem{'s' if counts['error'] != 1 else ''} to fix")
    if counts["warning"]:
        parts.append(f"{counts['warning']} warning{'s' if counts['warning'] != 1 else ''}")
    if counts["info"]:
        parts.append(f"{counts['info']} note{'s' if counts['info'] != 1 else ''}")
    return ", ".join(parts) + "."


apply_fix = fixes.apply_fix
