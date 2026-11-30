"""A downloadable support bundle with every secret and personal path removed.

Someone asking for help pastes or attaches this file, so the one rule is that
nothing in it can be used to sign in anywhere or to identify the person.
Redaction is layered on purpose, because no single layer is enough:

1. **By key name.** Any field whose name says it is a credential (`password`,
   `api_key`, `token`, `X-Api-Key`...) is masked whatever its value looks like.
2. **By shape.** URL credentials (`user:pass@host`), `?apikey=` style query
   parameters, `Authorization:` headers, JWTs, vendor token prefixes and the
   32-hex-character keys the *arr family issues are masked inside any string,
   so a log line is as safe as a settings row.
3. **By value.** The service's own stored secrets are collected and removed
   verbatim wherever they appear, even in a place no pattern anticipated.
4. **Paths.** Configured library, data and download folders become
   placeholders (`<library-1>`), and anything that looks like a home directory
   keeps its shape but loses the account name.

What is kept is what a maintainer needs: versions, which service is configured
and whether it answers, task results, queue states and the report itself.
"""

from __future__ import annotations

import io
import json
import logging
import os
import platform
import re
import sys
import threading
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)

REDACTED = "<redacted>"

#: Words that mark a field name as holding a credential. Compared against the
#: whole word, so `author_name` and `keyboard` stay readable.
_SECRET_WORDS = frozenset({
    "password", "passwd", "passphrase", "pass", "secret", "token", "tokens",
    "apikey", "passkey", "authorization", "auth", "cookie", "cookies",
    "session", "credential", "credentials", "signature", "sig", "otp", "totp",
    "bearer", "webhook", "key", "dsn",
})
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


_declared: frozenset | None = None


def declared_secret_fields() -> frozenset:
    """Credential fields ROMarr itself declares (import lists, connections,
    metadata providers), whatever they are called. `url` is left out: it is
    masked on those screens but its host is exactly what support needs."""
    global _declared
    if _declared is None:
        from .app import MASKED_ITEM_FIELDS
        from .metadata import SECRET_FIELDS
        names = {n for fields in MASKED_ITEM_FIELDS.values() for n in fields}
        names |= set(SECRET_FIELDS)
        _declared = frozenset(names - {"url", "urls"})
    return _declared


def is_secret_key(name: object) -> bool:
    """Whether a field *name* says its value is a credential."""
    if str(name) in declared_secret_fields():
        return True
    words = [w.lower() for w in _WORD.findall(str(name))]
    if not words:
        return False
    if any(w in _SECRET_WORDS for w in words):
        return True
    # `apikey`, `x-api-key` and `apiKey` all split differently; the joined
    # form catches the ones the word list misses.
    return "apikey" in "".join(words)


# --- shapes inside strings --------------------------------------------------

_URL_CREDENTIALS = re.compile(
    r"(?P<scheme>\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@\"'<>]*@")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_LABELLED = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?P<label>(?:api[_-]?key|apikey|x-api-key|access[_-]?token|auth[_-]?token|"
    r"token|passkey|password|passwd|pass|secret|client[_-]?secret|signature|sig|"
    r"rss[_-]?key|torrent[_-]?pass|sid|cookie|authorization|key)"
    r"[\"']?\s*[=:]\s*[\"']?)(?P<value>[^&\s\"'<>,;}]+)", re.I)
_SCHEME_TOKEN = re.compile(
    r"\b(?P<scheme>bearer|basic)\s+(?P<value>[A-Za-z0-9._~+/=-]{8,})", re.I)
_JWT = re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")
_VENDOR_TOKENS = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|"
    r"[\w-]{24}\.[\w-]{6}\.[\w-]{27,})\b")
#: Exactly 32 hex characters: the format Prowlarr, Sonarr and friends issue
#: API keys in. Not 40 or 64, which are SHA-1 and SHA-256 hashes a maintainer
#: needs to see to debug a verification.
_HEX_KEY = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])")

_WINDOWS_HOME = re.compile(
    r"(?P<head>[A-Za-z]:[\\/]+Users[\\/]+)(?![<])[^\\/\s\"'<>|:*?]+", re.I)
_UNIX_HOME = re.compile(r"(?P<head>/(?:home|Users)/)(?![<])[^/\s\"'<>:]+")
_ROOT_HOME = re.compile(r"(?<![\w/.-])/root(?=/|\b)")
_UNC = re.compile(r"\\\\(?![<])[^\\\s\"'<>]+\\[^\\\s\"'<>]+")


def _mask_labelled(match: re.Match) -> str:
    return match.group("label") + REDACTED


def scrub_text(text: str, *, roots: dict | None = None,
               literals: list | tuple = ()) -> str:
    """`text` with credentials and personal paths replaced by placeholders.

    `roots` maps a real folder to its placeholder; `literals` are secret values
    known from the configuration, removed verbatim. Safe to run twice.
    """
    out = str(text)
    for value in sorted({str(v) for v in literals if v and len(str(v)) >= 4},
                        key=len, reverse=True):
        out = out.replace(value, REDACTED)
    out = _URL_CREDENTIALS.sub(lambda m: f"{m.group('scheme')}{REDACTED}@", out)
    out = _SCHEME_TOKEN.sub(
        lambda m: f"{m.group('scheme')} {REDACTED}", out)
    out = _LABELLED.sub(_mask_labelled, out)
    out = _JWT.sub(REDACTED, out)
    out = _VENDOR_TOKENS.sub(REDACTED, out)
    out = _HEX_KEY.sub(REDACTED, out)
    out = _EMAIL.sub("<email>", out)
    for real, placeholder in sorted((roots or {}).items(),
                                    key=lambda kv: len(kv[0]), reverse=True):
        if real:
            out = _replace_root(out, real, placeholder)
    out = _WINDOWS_HOME.sub(lambda m: m.group("head") + "<user>", out)
    out = _UNIX_HOME.sub(lambda m: m.group("head") + "<user>", out)
    out = _ROOT_HOME.sub("/<user-home>", out)
    out = _UNC.sub(r"\\\\<host>\\<share>", out)
    return out


def _replace_root(text: str, real: str, placeholder: str) -> str:
    """Swap a folder for its placeholder in both slash styles, case-blind on
    Windows-looking paths, without touching a longer name that merely starts
    the same way."""
    variants = {real, real.replace("\\", "/"), real.replace("/", "\\")}
    for variant in variants:
        flags = re.I if re.match(r"^[A-Za-z]:", variant) else 0
        pattern = re.compile(re.escape(variant.rstrip("/\\"))
                             + r"(?=[\\/]|$|[\s\"'<>,;)])", flags)
        text = pattern.sub(lambda _m: placeholder, text)
    return text


def redact_value(value, *, roots: dict | None = None,
                 literals: list | tuple = ()):
    """A deep copy of `value` that is safe to publish."""
    def walk(item):
        if isinstance(item, dict):
            out = {}
            for key, val in item.items():
                clean_key = scrub_text(key, roots=roots, literals=literals)
                if is_secret_key(key) and not isinstance(val, bool):
                    out[clean_key] = REDACTED if _present(val) else val
                else:
                    out[clean_key] = walk(val)
            return out
        if isinstance(item, (list, tuple, set)):
            return [walk(v) for v in item]
        if isinstance(item, str):
            return scrub_text(item, roots=roots, literals=literals)
        if isinstance(item, (int, float, bool)) or item is None:
            return item
        return scrub_text(str(item), roots=roots, literals=literals)
    return walk(value)


def _present(value) -> bool:
    return value not in (None, "", [], {}, ())


# --- what the service knows is secret --------------------------------------

def _collect_secrets(value, found: set) -> None:
    if isinstance(value, dict):
        for key, val in value.items():
            if is_secret_key(key) and isinstance(val, (str, int)) \
                    and not isinstance(val, bool) and len(str(val)) >= 4:
                found.add(str(val))
            else:
                _collect_secrets(val, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_secrets(item, found)


def known_secrets(service) -> list[str]:
    """Every secret value this service holds, for verbatim removal."""
    found: set[str] = set()
    try:
        _collect_secrets(dict(service.store.settings), found)
    except Exception:  # noqa: BLE001 - a partial list still helps
        log.debug("could not read stored settings for the secret list")
    for owner, attr in ((getattr(service, "auth", None), "api_key"),
                        (getattr(getattr(service, "prowlarr", None), "_config", None), "api_key")):
        value = getattr(owner, attr, "") if owner is not None else ""
        if isinstance(value, str) and len(value) >= 4:
            found.add(value)
    env = getattr(service, "_env", None) or {}
    try:
        _collect_secrets(dict(env), found)
    except Exception:  # noqa: BLE001
        pass
    return sorted(found)


def known_roots(service) -> dict[str, str]:
    """Real folders -> placeholders, longest meaning first."""
    roots: dict[str, str] = {}

    def add(path, label):
        text = str(path or "").strip()
        if text and text not in roots and text not in ("/", "\\", "."):
            roots[text] = label

    try:
        add(service.store.path.parent, "<data>")
    except Exception:  # noqa: BLE001
        pass
    try:
        for n, cfg in enumerate(getattr(service, "game_libraries", []) or [], 1):
            add(service.library_root(cfg[0]), f"<library-{n}>")
        add(service.library, "<library>")
    except Exception:  # noqa: BLE001
        pass
    try:
        for n, row in enumerate(service.store.list_items("download_clients"), 1):
            add(row.get("save_path"), f"<downloads-{n}>")
    except Exception:  # noqa: BLE001
        pass
    try:
        add(service.store.settings.get("decompress_path"), "<decompress>")
        add(Path.home(), "<home>")
    except Exception:  # noqa: BLE001
        pass
    try:
        # Every other folder the service is confined to (global download and
        # completed folders, remapped client paths).
        for n, extra in enumerate(service._host_roots(), 1):
            add(extra, f"<folder-{n}>")
    except Exception:  # noqa: BLE001
        pass
    return roots


# --- the bundle -------------------------------------------------------------

README = """ROMarr support bundle

Everything in this archive was produced by ROMarr and passed through its
redaction filter. Secrets (passwords, API keys, tokens, cookies), the
credentials inside URLs, e-mail addresses and personal folder names are
replaced by placeholders such as <redacted>, <user> and <library-1>. The
settings database itself is never included.

Files:
  report.json        the health report: what is wrong and how to fix it
  status.json        the System status page's data
  settings.json      configuration, with credentials masked
  tasks.json         scheduled jobs and their last results
  queue.json         download queue rows (state, platform, age)
  logs.txt           recent log lines, redacted
  environment.json   versions, operating system, tools found

Please read the files before sharing them. Redaction is automatic, but you
are the last check.
"""


def _tool_versions() -> dict:
    import shutil
    found = {}
    for name in ("7zz", "7z", "bsdtar", "unar", "chdman", "git", "rclone"):
        path = shutil.which(name)
        found[name] = bool(path)
    return found


def _environment(service) -> dict:
    from .version import VERSION
    env_names = sorted(k for k in os.environ if k.startswith("ROMARR_"))
    try:
        from .build_info import get_build_info
        build = get_build_info(VERSION)
    except Exception:  # noqa: BLE001
        build = {}
    return {
        "version": VERSION,
        "build": build,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "tools": _tool_versions(),
        # Names only: the values of ROMARR_* variables can hold keys.
        "environment_variables_set": env_names,
        "container": Path("/.dockerenv").exists(),
    }


def _queue_rows(service) -> list[dict]:
    rows = []
    for item in list(getattr(service, "queue", []) or []):
        rows.append({k: getattr(item, k, "") for k in
                     ("state", "platform", "game", "release", "seeders",
                      "detail", "at", "indexer", "size")})
    return rows


def _log_lines(service, limit: int = 1000) -> str:
    ring = getattr(service, "logring", None)
    if ring is None:
        return ""
    rows = ring.tail(limit=limit).get("items", [])
    return "\n".join(f"{r['at']} {r['level']:<7} {r['name']}: {r['message']}"
                     for r in rows)


#: How long the status page's own probes may run for the bundle. The report
#: has already been bounded; this keeps the second look from undoing that.
STATUS_BUDGET_SECONDS = 10.0


_bounded_lock = threading.Lock()


def _bounded(service, name: str, fn, seconds: float):
    """`fn()` on a daemon thread, or TimeoutError after `seconds`.

    One worker per `name` per service: while a timed-out worker is still
    running it keeps its slot, so repeated downloads cannot stack up blocked
    workers or repeat the same network calls.
    """
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - re-raised below
            box["error"] = exc

    registry = service.__dict__.setdefault("_bundle_inflight", {})
    with _bounded_lock:
        held = registry.get(name)
        if held is not None and held.is_alive():
            raise TimeoutError("an earlier attempt is still running")
        thread = threading.Thread(target=run, daemon=True, name=f"bundle-{name}")
        registry[name] = thread
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError("section did not finish in time")
    if "error" in box:
        raise box["error"]
    return box["value"]


def build_bundle(service) -> bytes:
    """The redacted support archive for this service, as zip bytes."""
    from . import health

    roots = known_roots(service)
    literals = known_secrets(service)

    def clean(value):
        return redact_value(value, roots=roots, literals=literals)

    def section(producer):
        try:
            return clean(producer())
        except Exception as exc:  # noqa: BLE001 - a bundle must always build
            return {"error": f"{exc.__class__.__name__}: could not be collected"}

    sections = {
        "report.json": section(lambda: health.build_report(service)),
        "status.json": section(lambda: _bounded(service, "status", service.status, STATUS_BUDGET_SECONDS)),
        "settings.json": section(service.safe_settings),
        "tasks.json": section(lambda: {"items": service.scheduler.status()}),
        "queue.json": section(lambda: {"items": _queue_rows(service)}),
        "environment.json": section(lambda: _environment(service)),
    }
    try:
        logs = scrub_text(_log_lines(service), roots=roots, literals=literals)
    except Exception as exc:  # noqa: BLE001
        logs = f"{exc.__class__.__name__}: logs could not be collected"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README)
        for name, payload in sections.items():
            archive.writestr(name, json.dumps(payload, indent=2, default=str))
        archive.writestr("logs.txt", logs)
    return buf.getvalue()
