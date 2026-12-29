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

import copy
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
from urllib.parse import quote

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
    r"(?P<scheme>\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/?#\s\"'<>]*@")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_LABELLED = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?P<label>(?:api[_-]?key|apikey|x-api-key|access[_-]?token|auth[_-]?token|"
    r"token|passkey|password|passwd|pass|secret|client[_-]?secret|signature|sig|"
    r"rss[_-]?key|torrent[_-]?pass|sid|cookie|authorization|key)"
    r"[\"']?\s*[=:]\s*[\"']?)(?P<value>[^&\s\"'<>,;}]+)", re.I)
# Cookie headers may contain several credentials; a single label match
# cannot safely preserve their remaining values.
_COOKIE_HEADER = re.compile(r"(?im)\b(?:set-cookie|cookie)\s*:\s*(?P<value>[^\r\n]+)")
_QUOTED_LABEL = re.compile(
    r"(?i)(?P<label>[\"']?(?:password|passwd|passphrase|secret|token|api[_-]?key|"
    r"authorization|cookie|client[_-]?secret)[\"']?\s*[=:]\s*)"
    r"(?P<quote>[\"'])(?P<value>(?:\\.|(?!\2)[^\\\r\n])*)(?P=quote)")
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


def scrub_text(text: str, *, roots: dict | None = None,
               literals: list | tuple = ()) -> str:
    """`text` with credentials and personal paths replaced by placeholders.

    `roots` maps a real folder to its placeholder; `literals` are secret values
    known from the configuration, removed verbatim. Safe to run twice.
    """
    return _mask_known(str(text), roots or {}, literals)


def _mask_known(text: str, roots: dict, literals: list | tuple) -> str:
    """Mask the union of original sensitive ranges, retaining whole-root labels."""
    values = {}
    variable_patterns = set()
    separators = {"%20": r"(?:%20|\+)", "%2F": r"(?i:%2F|/)"}
    for value in literals:
        if value is not None and value != "":
            plain = str(value)
            values[re.escape(plain)] = len(plain)
            encoded = quote(plain, safe="")
            # Escape digits are case-insensitive. Spaces and slashes may
            # independently use form-style or path-preserving encodings.
            pattern = re.sub(r"%[0-9A-F]{2}",
                             lambda m: separators.get(m.group(), f"(?i:{m.group()})"),
                             re.escape(encoded))
            if any(escape in encoded for escape in separators):
                variable_patterns.add(pattern)
            else:
                values[pattern] = len(encoded)
    # All shape and literal matches must use the original text. Redacting
    # a short known secret inside a label first can conceal another secret.
    ranges = []
    for pattern in (_COOKIE_HEADER, _QUOTED_LABEL, _SCHEME_TOKEN, _LABELLED):
        ranges.extend((*m.span("value"), REDACTED) for m in pattern.finditer(text))
    userinfo = [(m.end("scheme"), m.end() - 1) for m in _URL_CREDENTIALS.finditer(text)]
    ranges.extend((start, end, REDACTED) for start, end in userinfo)
    # A URL's userinfo can look like an email together with its host.
    # Keep the diagnostic host when the username/password are already masked.
    ranges.extend((*m.span(), "<email>") for m in _EMAIL.finditer(text)
                  if not any(m.start() < end and m.end() > start for start, end in userinfo))
    for pattern, label in ((_JWT, REDACTED), (_VENDOR_TOKENS, REDACTED),
                           (_HEX_KEY, REDACTED),
                           (_ROOT_HOME, "/<user-home>"), (_UNC, r"\\<host>\<share>")):
        ranges.extend((*m.span(), label) for m in pattern.finditer(text))
    for pattern in (_WINDOWS_HOME, _UNIX_HOME):
        ranges.extend((m.end("head"), m.end(), "<user>") for m in pattern.finditer(text))
    if values:
        # Lookahead enumerates overlaps, and longest-first covers all matches
        # beginning at the same index without producing shorter fragments.
        pattern = re.compile("(?=(" + "|".join(sorted(values, key=lambda v: (-values[v], v))) + "))")
        ranges.extend((m.start(1), m.end(1), REDACTED) for m in pattern.finditer(text))
    # Separator variants have variable length. Match each independently so
    # a shorter form cannot hide a longer overlapping literal.
    for variant in variable_patterns:
        ranges.extend((m.start(1), m.end(1), REDACTED)
                      for m in re.finditer("(?=(" + variant + "))", text))
    for real, label in roots.items():
        for variant in {real, real.replace("\\", "/"), real.replace("/", "\\")} - {"", "/", "\\"}:
            flags = re.I if re.match(r"^[A-Za-z]:", variant) else 0
            pattern = re.compile(re.escape(variant.rstrip("/\\"))
                                 + r"(?=[\\/]|$|[\s\"'<>,;)])", flags)
            ranges.extend((m.start(), m.end(), label) for m in pattern.finditer(text))
    ranges = [span for span in ranges if span[0] < span[1]]
    if not ranges:
        return text

    merged = []
    # At the same start/end, prefer the configured root over a generic mask.
    for start, end, label in sorted(ranges, key=lambda v: (v[0], -v[1], v[2] == REDACTED)):
        if merged and start < merged[-1][1]:
            old_start, old_end, _old_label = merged[-1]
            if end > old_end:
                merged[-1] = (old_start, end, REDACTED)
        else:
            merged.append((start, end, label))
    parts = []
    cursor = 0
    for start, end, label in merged:
        parts.extend((text[cursor:start], label))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def redact_value(value, *, roots: dict | None = None,
                 literals: list | tuple = ()):
    """A deep copy of `value` that is safe to publish."""
    known_values = {str(v) for v in literals if v is not None}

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
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            # Only exact numeric matches are masked; unrelated counts and
            # durations remain numeric for diagnostics.
            if str(item) in known_values or (isinstance(item, float) and item.is_integer()
                                             and str(int(item)) in known_values):
                return REDACTED
            return item
        if isinstance(item, bool) or item is None:
            return item
        return scrub_text(str(item), roots=roots, literals=literals)
    return walk(value)


def _present(value) -> bool:
    return value not in (None, "", [], {}, ())


# --- what the service knows is secret --------------------------------------

def _collect_secrets(value, found: set) -> None:
    if isinstance(value, dict):
        for key, val in value.items():
            if is_secret_key(key):
                _collect_secret_values(val, found)
            else:
                _collect_secrets(val, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_secrets(item, found)


def _collect_secret_values(value, found: set) -> None:
    """Collect scalar values even under a structured credential field."""
    if isinstance(value, dict):
        for item in value.values():
            _collect_secret_values(item, found)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _collect_secret_values(item, found)
    elif isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
        found.add(str(value))


def known_secrets(service) -> list[str]:
    """Every secret value this service holds, for verbatim removal."""
    found: set[str] = set()
    with service.store._lock:
        settings = copy.deepcopy(dict(service.store.settings))
    _collect_secrets(settings, found)
    for owner, attr in ((getattr(service, "auth", None), "api_key"),
                        (getattr(getattr(service, "prowlarr", None), "_config", None), "api_key")):
        value = getattr(owner, attr, "") if owner is not None else ""
        if isinstance(value, str) and value:
            found.add(value)
    env = getattr(service, "_env", None) or {}
    _collect_secrets(dict(env), found)
    return sorted(found)


def known_roots(service) -> dict[str, str]:
    """Real folders -> placeholders, longest meaning first."""
    roots: dict[str, str] = {}

    def add(path, label):
        text = str(path or "").strip()
        if text and text not in roots and text not in ("/", "\\", "."):
            roots[text] = label

    add(service.store.path.parent, "<data>")
    for n, cfg in enumerate(getattr(service, "game_libraries", []) or [], 1):
        add(service.library_root(cfg[0]), f"<library-{n}>")
    add(service.library, "<library>")
    for n, row in enumerate(service.store.list_items("download_clients"), 1):
        add(row.get("save_path"), f"<downloads-{n}>")
    add(service.store.settings.get("decompress_path"), "<decompress>")
    add(Path.home(), "<home>")
    # Every other folder the service is confined to (global download and
    # completed folders, remapped client paths).
    for n, extra in enumerate(service._host_roots(), 1):
        add(extra, f"<folder-{n}>")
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


#: A non-report section may run for this long during collection. The report
#: gets its existing independent probe deadline plus a small packaging margin.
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


def report_incomplete(report: dict) -> bool:
    """A report with uncompleted checks or unknown backup coverage is partial."""
    run, total = report.get("checks_run"), report.get("checks_total")
    return ((isinstance(run, int) and isinstance(total, int) and run < total)
            or (isinstance(report.get("backup"), dict) and report["backup"].get("exists") is None))


def build_bundle(service, *, on_partial=None) -> bytes:
    """The redacted support archive for this service, as zip bytes."""
    from . import health

    def redaction_context():
        # Root resolution may touch a stalled mount. Never hold the store
        # lock across that external filesystem work.
        return known_roots(service), known_secrets(service)

    try:
        roots, literals = _bounded(service, "redaction", redaction_context, STATUS_BUDGET_SECONDS)
        context_available = True
    except Exception:  # noqa: BLE001 - fail closed, never export with partial metadata
        roots, literals = {}, []
        context_available = False
        log.warning("Health support bundle redaction context unavailable")

    def clean(value):
        return redact_value(value, roots=roots, literals=literals)

    partial = False

    def section(name, producer, budget=None):
        nonlocal partial
        if not context_available:
            partial = True
            return {"error": "Redaction context unavailable; section omitted"}
        try:
            def collect():
                payload = producer()
                return clean(payload), name == "report" and report_incomplete(payload)

            payload, incomplete = _bounded(service, name, collect,
                                           STATUS_BUDGET_SECONDS if budget is None else budget)
            if incomplete:
                partial = True
                log.warning("Health support bundle report incomplete")
            return payload
        except Exception as exc:  # noqa: BLE001 - a bundle must always build
            partial = True
            log.warning("Health support bundle %s unavailable (%s)", name, type(exc).__name__)
            return {"error": f"{type(exc).__name__}: could not be collected"}

    sections = {
        "report.json": section("report", lambda: health.build_report(service),
                               health.PROBE_DEADLINE_SECONDS + 1),
        "status.json": section("status", service.status),
        "settings.json": section("settings", service.safe_settings),
        "tasks.json": section("tasks", lambda: {"items": service.scheduler.status()}),
        "queue.json": section("queue", lambda: {"items": _queue_rows(service)}),
        "environment.json": section("environment", lambda: _environment(service)),
    }
    if not context_available:
        logs = "Redaction context unavailable; section omitted"
    else:
        try:
            logs = _bounded(service, "logs", lambda: scrub_text(
                _log_lines(service), roots=roots, literals=literals), STATUS_BUDGET_SECONDS)
        except Exception as exc:  # noqa: BLE001
            partial = True
            log.warning("Health support bundle logs unavailable (%s)", type(exc).__name__)
            logs = f"{exc.__class__.__name__}: logs could not be collected"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", README)
        for name, payload in sections.items():
            archive.writestr(name, json.dumps(payload, indent=2, default=str))
        archive.writestr("logs.txt", logs)
    if partial and on_partial is not None:
        on_partial()
    return buf.getvalue()
