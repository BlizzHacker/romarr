"""Fill a LanCache with your Steam games ahead of time, with SteamPrefill.

LanCache (lancache.net) caches game downloads on your network. SteamPrefill
downloads games through it so the next real download comes from the cache.
ROMarr does not download anything itself here: it runs the SteamPrefill
program you installed, with its documented ``prefill`` options, and keeps
the end of its output.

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
    """One background SteamPrefill run at a time, with the end of its output."""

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
        with self._lock:
            if self.state["running"]:
                raise RuntimeError("A prefill is already running")
            self.state = {"running": True, "provider": prov, "started": time.time(), "finished": 0.0,
                          "exit_code": None, "command": argv, "output": [], "completed_lines": []}
            self._thread = threading.Thread(target=self._run, args=(argv,),
                                            name="lancache-prefill", daemon=True)
            self._thread.start()
        return {"ok": True, "started": True, "provider": prov, "command": argv}

    def _run(self, argv: list[str]) -> None:
        tail: deque[str] = deque(maxlen=TAIL_LINES)
        completed_lines: list[str] = []
        code = None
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
            tail.append(f"Could not start SteamPrefill: {err}")
        with self._lock:
            self.state.update(running=False, finished=time.time(),
                              exit_code=code, output=list(tail),
                              completed_lines=list(completed_lines))

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
