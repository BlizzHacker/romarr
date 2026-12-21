"""Back off an indexer that refuses grabs, the way Sonarr and Radarr do.

An indexer that refuses an NZB or torrent download (an HTTP error such as a
429 for a used up grab quota, or a Newznab error document) is left out of
automatic grabs for a while, so the next pick goes to another indexer instead
of into the same refusal, and out of searches and RSS (Prowlarr.search asks
for the other indexers; ROMarr skips a directly configured one). A grab
through SABnzbd, NZBGet, NZBVortex, the standalone Usenet client or the Usenet
Blackhole reports a refusal, as ROMarr fetches the NZB for them, and so does a
.torrent ROMarr fetches through Prowlarr. The rules are the ones in Sonarr's
ProviderStatusServiceBase and EscalationBackOff:

* The first failure backs the indexer off for a minute. Each failure after it
  climbs one step of ``PERIODS``, up to a day.
* A refusal that carries a usable Retry-After backs off for that long (the
  parser caps it at a day) and does not climb. No refusal, with a Retry-After
  or without, cuts short a wait already running; Sonarr's exact Retry-After
  replaces it, which lets an out-of-order answer shorten a longer wait.
* A grab whose NZB ROMarr fetched from the indexer steps it back down one level
  and lifts the backoff, even if the download client rejects the upload,
  unless the indexer refused another grab after that fetch began.
* A gone NZB (404, 410, Newznab 300) is the release's problem, not the
  indexer's, and is not counted here.
* A directly configured indexer's searches count the same way
  (ROMarr._note_indexer_search), and a connection that never opened waits
  without climbing (``escalate=False``), as Sonarr's connection failure does.
  A working search does not lift a refused grab, though: Sonarr keeps one
  status for both, which lets an indexer at its grab limit, still answering
  searches, sit on the first step for ever.

What counts as a refusal goes a little further than Sonarr: it takes
Retry-After only from a 429 and does not count a Newznab error document
against the indexer, while ROMarr does both.

The state is keyed by the indexer's name as Prowlarr reports it, and saved
with ROMarr's state (``snapshot``/``restore``), as Sonarr keeps it in its
database: a restart does not send the next grab straight back to an indexer
that asked ROMarr to wait. Times are saved as wall-clock and turned back into
the monotonic clock on load, never longer than the longest backoff. Sonarr's
start-up grace period is left out: it shortens backoffs for connection
failures while the network comes up, and every refusal here is an answer the
indexer actually sent.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from urllib.parse import urlsplit

#: Seconds an indexer is backed off at each escalation level (Sonarr's EscalationBackOff).
PERIODS = (0, 60, 5 * 60, 15 * 60, 30 * 60, 60 * 60,
           3 * 60 * 60, 6 * 60 * 60, 12 * 60 * 60, 24 * 60 * 60)

#: How many indexers a saved snapshot may restore; more is not a real install.
MAX_TRACKED = 1000

log = logging.getLogger(__name__)


class IndexerStatus:
    """Per-indexer escalation level and the time its backoff ends."""

    def __init__(self, clock=time.monotonic, wall=time.time, on_change=None):
        """Start with every indexer available.

        ``clock`` and ``wall`` are injectable for tests. ``on_change`` is
        called, outside the lock, after every change worth saving.
        """
        self._clock = clock
        self._wall = wall
        self._on_change = on_change
        self._lock = threading.Lock()
        self._status: dict[str, tuple[int, float]] = {}
        # When each indexer last refused, so a success observed before that
        # refusal cannot undo it.
        self._refused_at: dict[str, float] = {}
        # Each indexer's name as last reported, for display.
        self._names: dict[str, str] = {}
        # Whether each indexer's last refusal was a grab or a search.
        self._refused_by: dict[str, str] = {}

    @staticmethod
    def _key(indexer: str) -> str:
        """The name an indexer is tracked under (Prowlarr's name, case folded)."""
        return (indexer or "").strip().casefold()

    #: The same, for callers matching names against ``blocked()``.
    key = _key

    def record_failure(self, indexer: str, retry_after: float | None = None, *,
                       escalate: bool = True, kind: str = "grab") -> float:
        """Back ``indexer`` off; returns the backoff in seconds (0 for an unnamed indexer).

        ``escalate=False`` is Sonarr's connection failure: a connection that
        never opened does not climb the ladder, though it still waits.
        ``kind`` is what was refused, "grab" or "search" (see record_success).
        """
        key = self._key(indexer)
        if not key:
            return 0.0
        with self._lock:
            now = self._clock()
            level, until = self._status.get(key, (0, 0.0))
            exact = retry_after is not None and retry_after > 0
            escalate = escalate and not exact
            if level == 0:
                level, escalate = 1, False
            if escalate:
                level = min(len(PERIODS) - 1, level + 1)
            # No refusal cuts short a wait already running: only a success
            # lifts it. Overlapping grabs and searches can answer out of
            # order, and the longer wait is the graceful one.
            asked = float(retry_after) if exact else float(PERIODS[level])
            backoff = max(asked, until - now)
            self._status[key] = (level, now + backoff)
            self._refused_at[key] = now
            self._names[key] = indexer.strip()
            if kind == "search":
                # A refused grab stays on record until a grab succeeds: a
                # search failing after it must not let working searches lift it.
                self._refused_by.setdefault(key, "search")
            else:
                self._refused_by[key] = "grab"
        self._changed()
        return backoff

    def now(self) -> float:
        """The current reading of this tracker's clock, to pass to ``record_success``."""
        return self._clock()

    def record_success(self, indexer: str, since: float | None = None, *,
                       kind: str = "grab") -> None:
        """Step ``indexer`` down one level and lift its backoff.

        ``since`` is when the successful fetch began (from ``now()``). A
        refusal recorded after it, or at the same clock reading, is newer than
        the success and stands: two grabs can overlap, and the older one
        finishing last must not lift the newer one's backoff.

        A working search (``kind="search"``) does not lift a refused grab, nor
        a search refusal that followed one, until a grab succeeds: an indexer
        at its grab limit still answers searches, and letting those step it
        down would keep it on the first rung, one refused grab a minute.
        Sonarr keeps one status for both.
        """
        key = self._key(indexer)
        with self._lock:
            if since is not None and self._refused_at.get(key, float("-inf")) >= since:
                return
            if kind == "search" and self._refused_by.get(key, "grab") == "grab":
                return
            level, _ = self._status.get(key, (0, 0.0))
            if not level:
                return
            self._status[key] = (level - 1, 0.0)
            if kind != "search":
                # A grab went through: the refused grab is behind it.
                self._refused_by.pop(key, None)
        self._changed()

    def _changed(self) -> None:
        """Tell the owner the state changed; a failure to save never breaks a grab."""
        if self._on_change is None:
            return
        try:
            self._on_change()
        except Exception as err:  # noqa: BLE001 - saving is best effort
            log.warning("could not save indexer backoff: %s", err.__class__.__name__)

    def snapshot(self) -> dict[str, dict[str, float]]:
        """Every indexer with a level or a backoff, ``until`` as a Unix time (0: none)."""
        with self._lock:
            now, wall = self._clock(), self._wall()
            out = {}
            for key, (level, until) in self._status.items():
                left = max(0.0, until - now)
                if level or left:
                    out[key] = {"name": self._names.get(key, key), "level": level,
                                "until": round(wall + left, 3) if left else 0,
                                "by": self._refused_by.get(key, "grab")}
            return out

    def restore(self, saved) -> None:
        """Load a ``snapshot``; anything malformed is skipped, not trusted."""
        if not isinstance(saved, dict):
            return
        with self._lock:
            now, wall = self._clock(), self._wall()
            for name, row in list(saved.items())[:MAX_TRACKED]:
                key = self._key(name) if isinstance(name, str) else ""
                if not key or len(key) > 200 or not isinstance(row, dict):
                    continue
                try:
                    level = int(row.get("level") or 0)
                    until = float(row.get("until") or 0)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(until):
                    continue
                level = min(max(level, 0), len(PERIODS) - 1)
                # A clock set back, or a hand-edited file, never holds an
                # indexer back longer than the longest backoff.
                left = min(max(0.0, until - wall), float(PERIODS[-1]))
                if level or left:
                    self._status[key] = (level, now + left)
                    shown = row.get("name")
                    self._names[key] = shown.strip()[:200] if isinstance(shown, str) and shown.strip() else key
                    self._refused_by[key] = "search" if row.get("by") == "search" else "grab"

    def blocked(self) -> dict[str, float]:
        """Every indexer backing off now, by name, with the seconds left."""
        with self._lock:
            now = self._clock()
            return {self._names.get(key, key): until - now
                    for key, (_, until) in self._status.items() if until > now}

    def blocked_for(self, indexer: str) -> float:
        """Seconds left on ``indexer``'s backoff, 0 when it is available."""
        with self._lock:
            _, until = self._status.get(self._key(indexer), (0, 0.0))
            return max(0.0, until - self._clock())

    def available(self, releases):
        """The releases whose indexer is not backed off, in their original order."""
        blocked = {name for name in {getattr(r, "indexer", "") for r in releases}
                   if self.blocked_for(name)}
        if not blocked:
            return list(releases)
        return [r for r in releases if getattr(r, "indexer", "") not in blocked]


class GrabPacer:
    """At most one grab every ``interval`` seconds per host, as Sonarr paces them.

    Sonarr's DownloadService waits before every grab whose link is not a
    magnet (RateLimitService.WaitAndPulse, two seconds per host), so a burst
    of grabs -- an RSS pass, a Wanted sweep, a request falling through to its
    next release -- reaches an indexer, or the Prowlarr in front of it, one
    at a time. Each caller takes the next free slot under the lock and waits
    for it outside the lock, so concurrent grabs queue in order.
    """

    def __init__(self, interval: float = 2.0, clock=time.monotonic, sleep=time.sleep):
        """``clock`` and ``sleep`` are injectable for tests."""
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self._started: dict[str, float] = {}

    def _host(self, url: str) -> str:
        """The host a link reaches, or "" for one that is not paced."""
        try:
            parts = urlsplit(str(url or ""))
        except ValueError:
            return ""
        host = (parts.hostname or "").lower()
        if parts.scheme.lower() not in ("http", "https") or not host or self.interval <= 0:
            return ""
        return host

    def _take(self, book: dict[str, float], host: str) -> float:
        """Reserve ``host``'s next slot in ``book`` and wait for it; the seconds waited."""
        with self._lock:
            now = self._clock()
            slot = max(now, book.get(host, now))
            book[host] = slot + self.interval
            # Hosts whose slots have all passed need no memory.
            for done in [h for h, at in book.items() if at <= now]:
                del book[done]
        delay = slot - now
        if delay > 0:
            self._sleep(delay)
        return max(0.0, delay)

    def wait(self, url: str) -> float:
        """Wait for this host's next slot; returns the seconds waited.

        Called before a grab takes any lock, so waiting holds nothing up.
        """
        host = self._host(url)
        return self._take(self._next, host) if host else 0.0

    def start(self, url: str) -> float:
        """Called as the grab reaches the host; returns the seconds waited.

        After ``wait``, this waits only when the grab was held up between the
        two (two grabs queued behind the same lock reach the host together),
        so the interval holds where it matters, at the request itself.
        """
        host = self._host(url)
        return self._take(self._started, host) if host else 0.0
