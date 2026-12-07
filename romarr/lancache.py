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
MODE_KEY = "lancache_prefill_mode"
OS_KEY = "lancache_prefill_os"
MODES = ("selected", "recent", "all")
OS_CHOICES = ("windows", "linux", "macos")
TIMEOUT_SECONDS = 6 * 3600
TAIL_LINES = 40
_NAME = re.compile(r"^SteamPrefill(?:\.exe)?$", re.I)


def validate_program(path: str) -> Path:
    """The SteamPrefill program at `path`, or ValueError saying why not."""
    text = str(path or "").strip()
    if not text:
        raise ValueError("Set the path to SteamPrefill first")
    program = Path(text)
    if not program.is_absolute():
        raise ValueError("The SteamPrefill path must be absolute")
    if not _NAME.match(program.name):
        raise ValueError("The program must be named SteamPrefill")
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


def command(program: Path, mode: str = "selected", system: str = "windows") -> list[str]:
    """The argv for one run. 'selected' prefills only what select-apps chose."""
    mode = parse_mode(mode)
    system = str(system or "windows").lower()
    if system not in OS_CHOICES:
        system = "windows"
    argv = [str(program), "prefill", "--no-ansi", "--os", system]
    if mode == "recent":
        argv += ["--recent", "--recently-purchased"]
    elif mode == "all":
        argv.append("--all")
    return argv


class PrefillRunner:
    """One background SteamPrefill run at a time, with the end of its output."""

    def __init__(self, popen=subprocess.Popen):
        self._popen = popen
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.state = {"running": False, "started": 0.0, "finished": 0.0,
                      "exit_code": None, "command": [], "output": []}

    def status(self) -> dict:
        with self._lock:
            return dict(self.state, output=list(self.state["output"]))

    def start(self, path: str, mode: str, system: str = "windows", *, dry_run: bool = False) -> dict:
        argv = command(validate_program(path), mode, system)
        if dry_run:
            return {"ok": True, "dry_run": True, "command": argv}
        with self._lock:
            if self.state["running"]:
                raise RuntimeError("A prefill is already running")
            self.state = {"running": True, "started": time.time(), "finished": 0.0,
                          "exit_code": None, "command": argv, "output": []}
            self._thread = threading.Thread(target=self._run, args=(argv,),
                                            name="lancache-prefill", daemon=True)
            self._thread.start()
        return {"ok": True, "started": True, "command": argv}

    def _run(self, argv: list[str]) -> None:
        tail: deque[str] = deque(maxlen=TAIL_LINES)
        code = None
        try:
            proc = self._popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, text=True, errors="replace")
            deadline = time.monotonic() + TIMEOUT_SECONDS
            for line in proc.stdout:
                tail.append(line.rstrip()[:500])
                with self._lock:
                    self.state["output"] = list(tail)
                if time.monotonic() > deadline:
                    proc.kill()
                    tail.append("Stopped: the prefill ran longer than six hours")
                    break
            code = proc.wait()
        except OSError as err:
            tail.append(f"Could not start SteamPrefill: {err}")
        with self._lock:
            self.state.update(running=False, finished=time.time(),
                              exit_code=code, output=list(tail))

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)
