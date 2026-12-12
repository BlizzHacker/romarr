"""Observe supported game launches without guessing the duration of a closed tab."""
from __future__ import annotations

import datetime as dt
import logging
import secrets
import threading
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)
MIN_AUTOMATIC_SECONDS = 2
MAX_NATIVE_SECONDS = 24 * 3600
MAX_BROWSER_SECONDS = 12 * 3600
BROWSER_LEASE = 40
BROWSER_LIMIT = 32
NATIVE_LIMIT = 32


@dataclass
class _Browser:
    title: str
    platform: str
    day: str
    last: float
    started: float
    seconds: float = 0.0


class PlayTime:
    """In-memory observations; only completed intervals enter the journal."""
    def __init__(self, journal, enabled, *, clock=time.monotonic):
        self.journal = journal
        self.enabled = enabled
        self.clock = clock
        self._lock = threading.Lock()
        self._browser: dict[str, _Browser] = {}
        self._native = 0

    def _write(self, title, platform, day, seconds, source):
        if seconds < MIN_AUTOMATIC_SECONDS or not self.enabled():
            return
        try:
            self.journal().add_automatic(title=title, platform=platform,
                                         played_on=day, seconds=int(seconds), source=source)
        except Exception:     # telemetry must never fail launching or closing a game
            log.warning("Could not persist automatic %s play time", source, exc_info=True)

    def watch_native(self, title: str, platform: str, process) -> bool:
        """Watch a real emulator process, never a dry run or a companion app."""
        if not self.enabled() or not title or not platform:
            return False
        with self._lock:
            if self._native >= NATIVE_LIMIT:
                return False
            self._native += 1
        start, day = self.clock(), dt.date.today().isoformat()

        def run():
            try:
                # The same Popen can be observed by Discord; waiting tracks only
                # shutdown and doesn't send a signal, capture output or block UI.
                if process.wait(timeout=MAX_NATIVE_SECONDS) == 0:
                    self._write(title, platform, day, min(self.clock() - start,
                                MAX_NATIVE_SECONDS), "native")
            except Exception:  # timeout, closed handle, or unproved exit
                pass
            finally:
                with self._lock:
                    self._native -= 1
        try:
            threading.Thread(target=run, name="romarr-native-play-time", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._native -= 1
            return False
        return True

    def open_browser(self, title: str, platform: str) -> str:
        if not self.enabled() or not title or not platform:
            return ""
        self.expire()
        with self._lock:
            if len(self._browser) >= BROWSER_LIMIT:
                return ""
            token = secrets.token_urlsafe(24)
            now = self.clock()
            self._browser[token] = _Browser(title, platform, dt.date.today().isoformat(), now, now)
            return token

    def browser_event(self, token: str, *, closed: bool, credit: bool) -> bool:
        """Credit only clock intervals bounded by visible-player signals."""
        with self._lock:
            if not self.enabled():
                self._browser.pop(token, None)
                return False
            row = self._browser.get(token)
            if row is None:
                return False
            now = self.clock()
            stale = now - row.last > BROWSER_LEASE
            cap = now - row.started > MAX_BROWSER_SECONDS
            if not stale and not cap and credit:
                row.seconds += max(0, now - row.last)
            if closed or stale or cap:
                del self._browser[token]
            else:
                row.last = now
                return True
        self._write(row.title, row.platform, row.day, row.seconds, "browser")
        return closed and not (stale or cap)

    def browser_active(self) -> bool:
        with self._lock:
            return bool(self._browser)

    def expire(self) -> str:
        """A vanished tab records its proven intervals, never time after its last pulse."""
        now = self.clock()
        with self._lock:
            if not self.enabled():
                self._browser.clear()
                return "Automatic play time is disabled"
            expired = [self._browser.pop(key) for key, row in list(self._browser.items())
                       if now - row.last > BROWSER_LEASE or now - row.started > MAX_BROWSER_SECONDS]
        for row in expired:
            self._write(row.title, row.platform, row.day, row.seconds, "browser")
        return f"Closed {len(expired)} expired browser play session(s)"
