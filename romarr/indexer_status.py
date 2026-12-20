"""Back off an indexer that refuses grabs, the way Sonarr and Radarr do.

An indexer that refuses an NZB download (an HTTP error such as a 429 for a
used up grab quota, or a Newznab error document) is left out of automatic
grabs for a while, so the next pick goes to another indexer instead of into
the same refusal. Only grabs sent to SABnzbd can report a refusal: NZBGet is
handed the URL, and NZBVortex's own fetch does not classify the indexer's
answer. The rules are the ones in Sonarr's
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

What counts as a refusal goes a little further than Sonarr: it takes
Retry-After only from a 429 and does not count a Newznab error document
against the indexer, while ROMarr does both.

Sonarr keeps this in its database and so also has a start-up grace period;
here the state is kept in memory, keyed by the indexer's name as Prowlarr
reports it, and a restart simply clears it.
"""

from __future__ import annotations

import threading
import time

#: Seconds an indexer is backed off at each escalation level (Sonarr's EscalationBackOff).
PERIODS = (0, 60, 5 * 60, 15 * 60, 30 * 60, 60 * 60,
           3 * 60 * 60, 6 * 60 * 60, 12 * 60 * 60, 24 * 60 * 60)


class IndexerStatus:
    """Per-indexer escalation level and the time its backoff ends."""

    def __init__(self, clock=time.monotonic):
        """Start with every indexer available; ``clock`` is injectable for tests."""
        self._clock = clock
        self._lock = threading.Lock()
        self._status: dict[str, tuple[int, float]] = {}
        # When each indexer last refused, so a success observed before that
        # refusal cannot undo it.
        self._refused_at: dict[str, float] = {}

    @staticmethod
    def _key(indexer: str) -> str:
        """The name an indexer is tracked under (Prowlarr's name, case folded)."""
        return (indexer or "").strip().casefold()

    def record_failure(self, indexer: str, retry_after: float | None = None) -> float:
        """Back ``indexer`` off; returns the backoff in seconds (0 for an unnamed indexer)."""
        key = self._key(indexer)
        if not key:
            return 0.0
        with self._lock:
            now = self._clock()
            level, until = self._status.get(key, (0, 0.0))
            exact = retry_after is not None and retry_after > 0
            escalate = not exact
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
            return backoff

    def now(self) -> float:
        """The current reading of this tracker's clock, to pass to ``record_success``."""
        return self._clock()

    def record_success(self, indexer: str, since: float | None = None) -> None:
        """Step ``indexer`` down one level and lift its backoff.

        ``since`` is when the successful fetch began (from ``now()``). A
        refusal recorded after it, or at the same clock reading, is newer than
        the success and stands: two grabs can overlap, and the older one
        finishing last must not lift the newer one's backoff.
        """
        key = self._key(indexer)
        with self._lock:
            if since is not None and self._refused_at.get(key, float("-inf")) >= since:
                return
            level, _ = self._status.get(key, (0, 0.0))
            if level:
                self._status[key] = (level - 1, 0.0)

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
