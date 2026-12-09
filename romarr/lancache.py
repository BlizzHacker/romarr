"""Fill a LanCache with your games ahead of time, with tpill90's prefill tools.

LanCache (lancache.net) caches game downloads on your network. SteamPrefill
downloads games through it so the next real download comes from the cache.
ROMarr does not download anything itself here: it runs the SteamPrefill,
EpicPrefill or BattleNetPrefill program you installed, with its documented
``prefill`` options, and keeps the end of its output. A scheduled run goes
through every configured program, one after another.

``check_dns`` is the documented way to see whether clients will use the
cache at all: Steam looks up ``lancache.steamcontent.com`` and uses the
cache at the address it resolves to.

Off until ``lancache_steam_prefill`` names the program. Only a file named
SteamPrefill (or SteamPrefill.exe) runs, never a shell, and never two runs
at once. SteamPrefill keeps its own Steam login and its own app selection
(``SteamPrefill select-apps``); ROMarr only says which extra games to add:
the ones played recently, or every owned game.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

PATH_KEY = "lancache_steam_prefill"
EPIC_PATH_KEY = "lancache_epic_prefill"
BATTLENET_PATH_KEY = "lancache_battlenet_prefill"
MODE_KEY = "lancache_prefill_mode"
OS_KEY = "lancache_prefill_os"
SCHEDULE_KEY = "lancache_prefill_interval_hours"
ADDRESS_KEY = "lancache_address"
STEAM_DISCOVERY_HOST = "lancache.steamcontent.com"
PROVIDERS = ("steam", "epic", "battlenet")
PROVIDER_KEYS = {
    "steam": PATH_KEY,
    "epic": EPIC_PATH_KEY,
    "battlenet": BATTLENET_PATH_KEY,
}
MODES = ("selected", "recent", "all")
OS_CHOICES = ("windows", "linux", "macos")
TIMEOUT_SECONDS = 6 * 3600
TAIL_LINES = 40
_PROVIDER_NAMES = {
    "steam": ("SteamPrefill", re.compile(r"^SteamPrefill(?:\.exe)?$", re.I)),
    "epic": ("EpicPrefill", re.compile(r"^EpicPrefill(?:\.exe)?$", re.I)),
    "battlenet": ("BattleNetPrefill", re.compile(r"^BattleNetPrefill(?:\.exe)?$", re.I)),
}


def parse_provider(value) -> str:
    prov = str(value or "steam").strip().lower()
    if prov not in PROVIDERS:
        raise ValueError("provider must be one of: " + ", ".join(PROVIDERS))
    return prov


def validate_program(path: str, provider: str = "steam") -> Path:
    """The prefill program at `path`, or ValueError saying why not."""
    prov = parse_provider(provider)
    expected_label, pattern = _PROVIDER_NAMES[prov]
    text = str(path or "").strip()
    if not text:
        raise ValueError(f"Set the path to {expected_label} first")
    program = Path(text)
    if not program.is_absolute():
        raise ValueError(f"The {expected_label} path must be absolute")
    if not pattern.match(program.name):
        raise ValueError(f"The program must be named {expected_label}")
    if not program.is_file():
        raise ValueError(f"No file at {program}")
    if os.name != "nt" and not os.access(program, os.X_OK):
        raise ValueError(f"{program} is not executable")
    return program


def parse_mode(value) -> str:
    mode = str(value or "selected").strip().lower()
    if mode not in MODES:
        raise ValueError("lancache_prefill_mode must be one of: " + ", ".join(MODES))
    return mode


def command(program: Path, mode: str = "selected", system: str = "windows",
            provider: str = "steam") -> list[str]:
    """The argv for one run. 'selected' prefills only what select-apps chose."""
    prov = parse_provider(provider)
    mode = parse_mode(mode)
    if prov == "steam":
        system = str(system or "windows").lower()
        if system not in OS_CHOICES:
            system = "windows"
        argv = [str(program), "prefill", "--no-ansi", "--os", system]
        if mode == "recent":
            argv += ["--recent", "--recently-purchased"]
        elif mode == "all":
            argv.append("--all")
        return argv
    argv = [str(program), "prefill", "--no-ansi"]
    if mode == "all":
        argv.append("--all")
    return argv


_COMPLETED_LINE = re.compile(
    r"^(?:\[[^\]]+\]\s*)*(.+?)\s*(?:-|—|:)\s*(?:already up to date|downloaded|up to date|prefilled)\b",
    re.I,
)


def extract_completed_title(line: str) -> str:
    """Extract the completed game title from a successful prefill log line, or ''."""
    m = _COMPLETED_LINE.search(str(line or "").strip())
    return m.group(1).strip() if m else ""


def reconcile_cached_games(owned_titles: list[str], output_lines: list[str]) -> dict:
    """Reconcile owned PC titles against completed prefill records."""
    completed: set[str] = set()
    for line in output_lines or []:
        t = extract_completed_title(line)
        if t:
            completed.add(t.casefold())
    cached: list[str] = []
    pending: list[str] = []
    seen: set[str] = set()
    for raw in owned_titles or []:
        title = str(raw or "").strip()
        key = title.casefold()
        if not title or key in seen:
            continue
        seen.add(key)
        if key in completed:
            cached.append(title)
        else:
            pending.append(title)
    return {
        "total": len(cached) + len(pending),
        "cached_count": len(cached),
        "pending_count": len(pending),
        "cached": cached[:50],
        "pending": pending[:50],
    }


class PrefillRunner:
    """One background prefill run at a time, with the end of its output."""

    def __init__(self, popen=subprocess.Popen):
        self._popen = popen
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.state = {"running": False, "started": 0.0, "finished": 0.0,
                      "exit_code": None, "command": [], "output": [], "completed_lines": []}

    def status(self) -> dict:
        with self._lock:
            return dict(
                self.state,
                output=list(self.state["output"]),
                completed_lines=list(self.state.get("completed_lines", [])),
            )

    def start(self, path: str, mode: str, system: str = "windows", *,
              dry_run: bool = False, provider: str = "steam") -> dict:
        prov = parse_provider(provider)
        argv = command(validate_program(path, prov), mode, system, prov)
        if dry_run:
            return {"ok": True, "dry_run": True, "provider": prov, "command": argv}
        self._launch([(prov, argv)])
        return {"ok": True, "started": True, "provider": prov, "command": argv}

    def start_many(self, jobs: list[tuple[str, str]], mode: str, system: str = "windows", *,
                   dry_run: bool = False) -> dict:
        """Run several prefill programs one after another, as one run.

        `jobs` is [(provider, path)]. Every program is checked before any
        starts, so a bad path fails the whole run up front.
        """
        planned = []
        for provider, path in jobs:
            prov = parse_provider(provider)
            planned.append((prov, command(validate_program(path, prov), mode, system, prov)))
        if not planned:
            raise ValueError("Set the path to SteamPrefill, EpicPrefill or BattleNetPrefill first")
        out = {"ok": True, "providers": [p for p, _ in planned],
               "commands": [argv for _, argv in planned]}
        if dry_run:
            return dict(out, dry_run=True)
        self._launch(planned)
        return dict(out, started=True)

    def _launch(self, planned: list[tuple[str, list[str]]]) -> None:
        with self._lock:
            if self.state["running"]:
                raise RuntimeError("A prefill is already running")
            prov, argv = planned[0]
            self.state = {"running": True, "provider": prov, "started": time.time(), "finished": 0.0,
                          "exit_code": None, "command": argv, "output": [], "completed_lines": [],
                          "queue": [p for p, _ in planned[1:]], "results": []}
            self._thread = threading.Thread(target=self._run_all, args=(planned,),
                                            name="lancache-prefill", daemon=True)
            self._thread.start()

    def _run_all(self, planned: list[tuple[str, list[str]]]) -> None:
        tail: deque[str] = deque(maxlen=TAIL_LINES)
        completed_lines: list[str] = []
        results = []
        worst = 0
        for i, (prov, argv) in enumerate(planned):
            with self._lock:
                self.state.update(provider=prov, command=argv,
                                  queue=[p for p, _ in planned[i + 1:]])
            if len(planned) > 1:
                tail.append(f"== {_PROVIDER_NAMES[prov][0]} ==")
            code = self._run(argv, tail, completed_lines)
            results.append({"provider": prov, "exit_code": code})
            if code != 0:
                worst = code if code is not None else (worst or -1)
        with self._lock:
            self.state.update(running=False, finished=time.time(), queue=[],
                              exit_code=worst if len(planned) > 1 else results[0]["exit_code"],
                              results=results, output=list(tail),
                              completed_lines=list(completed_lines))

    def _run(self, argv: list[str], tail: deque, completed_lines: list[str]):
        code = None
        name = Path(argv[0]).name
        try:
            proc = self._popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, text=True, errors="replace")
            deadline = time.monotonic() + TIMEOUT_SECONDS
            for line in proc.stdout:
                clean = line.rstrip()[:500]
                tail.append(clean)
                if extract_completed_title(clean) and len(completed_lines) < 5000:
                    completed_lines.append(clean)
                with self._lock:
                    self.state["output"] = list(tail)
                    self.state["completed_lines"] = list(completed_lines)
                if time.monotonic() > deadline:
                    proc.kill()
                    tail.append("Stopped: the prefill ran longer than six hours")
                    break
            code = proc.wait()
        except OSError as err:
            tail.append(f"Could not start {name}: {err}")
        return code

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)



def parse_address(value) -> str:
    """The LanCache server's IP address, or "" for none."""
    text = str(value or "").strip()
    if not text:
        return ""
    import ipaddress
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise ValueError("lancache_address must be the LanCache server's IP address") from None


def check_dns(address: str = "", resolve=None) -> dict:
    """Whether Steam on this network would find the cache.

    Steam looks up ``lancache.steamcontent.com``; LanCache's DNS answers it
    with the cache's address. With `address` set, the check passes only when
    the name resolves to it; without, it passes when it resolves to a
    private address at all.
    """
    import ipaddress
    import socket
    if resolve is None:
        def resolve(host):
            return sorted({info[4][0] for info in socket.getaddrinfo(host, 80, proto=socket.IPPROTO_TCP)})
    want = parse_address(address)
    try:
        found = list(resolve(STEAM_DISCOVERY_HOST))
    except OSError as err:
        return {"ok": False, "host": STEAM_DISCOVERY_HOST, "addresses": [], "expected": want,
                "message": f"{STEAM_DISCOVERY_HOST} does not resolve here ({err}). "
                           "Steam will download without the cache."}
    private = [a for a in found if _is_private(ipaddress, a)]
    if want:
        ok = want in found
        message = (f"{STEAM_DISCOVERY_HOST} points at your LanCache ({want})." if ok else
                   f"{STEAM_DISCOVERY_HOST} resolves to {', '.join(found) or 'nothing'}, "
                   f"not your LanCache at {want}. Point your DNS at LanCache's DNS.")
    else:
        ok = bool(private)
        message = (f"{STEAM_DISCOVERY_HOST} points at {', '.join(private)} on your network."
                   if ok else
                   f"{STEAM_DISCOVERY_HOST} resolves to {', '.join(found) or 'nothing'}, "
                   "which is not on your network, so Steam will skip the cache.")
    return {"ok": ok, "host": STEAM_DISCOVERY_HOST, "addresses": found,
            "expected": want, "message": message}


def _is_private(ipaddress, value: str) -> bool:
    try:
        return ipaddress.ip_address(value).is_private
    except ValueError:
        return False
