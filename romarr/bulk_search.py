"""One background job that searches many games, one after another.

Behind "Retry failed" on the Queue and "Search failed" and "Search selected"
on Wanted. Every game costs a search on every indexer, so the games are taken
one at a time with a pause between them, and the job can be stopped. What
searching one game means is the caller's: `start` takes it as `step`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger("romarr")

#: What `step` may answer. A skipped game cost no search.
OUTCOMES = ("grabbed", "not_found", "skipped")


class BulkSearch:
    """Runs at most one job at a time and remembers how the last one went."""

    #: Seconds between two searches, so a long list does not hammer indexers.
    PAUSE = 5.0

    def __init__(self, pause: float | None = None):
        self.pause = self.PAUSE if pause is None else pause
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None
        self._state: dict = {"running": False}

    def start(self, scope: str, games: list[dict], step: Callable[[dict], str]) -> bool:
        """Search `games` in the background; False when a job is already running."""
        with self._lock:
            if self._state["running"]:
                return False
            self._stop = stop = threading.Event()
            self._state = {"running": True, "scope": scope, "total": len(games), "done": 0,
                           **dict.fromkeys(OUTCOMES, 0),
                           "current": None, "cancelled": False, "message": ""}
            self._thread = thread = threading.Thread(
                target=self._run, args=(list(games), step, stop),
                name="romarr-bulk-search", daemon=True)
        try:
            thread.start()
        except RuntimeError:
            self._finish()
            raise
        return True

    def _run(self, games: list[dict], step: Callable[[dict], str], stop: threading.Event) -> None:
        """Take each game in turn until the list ends or the job is stopped."""
        try:
            for number, item in enumerate(games, 1):
                if stop.is_set():
                    break
                with self._lock:
                    self._state["current"] = {"game": item["game"], "platform": item["platform"]}
                try:
                    outcome = step(item)
                except Exception as err:  # noqa: BLE001 - one bad game must not stop the rest
                    log.warning("bulk search for %r failed: %s", item["game"], type(err).__name__)
                    outcome = "not_found"
                with self._lock:
                    self._state[outcome] += 1
                    self._state["done"] += 1
                    self._state["current"] = None
                if outcome != "skipped" and number < len(games) and stop.wait(self.pause):
                    break
        finally:
            self._finish()

    def _finish(self) -> None:
        """Close the job and say in one line how it went."""
        with self._lock:
            state = self._state
            message = (f"Searched {state['grabbed'] + state['not_found']} game(s): "
                       f"{state['grabbed']} grabbed, {state['not_found']} without a usable release")
            if state["skipped"]:
                message += f", {state['skipped']} skipped (already downloading, being searched or no longer listed)"
            if state["cancelled"]:
                message = f"Stopped after {state['done']} of {state['total']}. {message}"
            state.update(running=False, current=None, message=message)

    def status(self) -> dict:
        """The running job or, when none is, the last one."""
        with self._lock:
            return dict(self._state)

    def cancel(self) -> bool:
        """Stop after the game being searched now; False when nothing is running."""
        with self._lock:
            if not self._state["running"]:
                return False
            self._state["cancelled"] = True
            self._stop.set()
            return True

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the job to end; whether it has."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.status()["running"]
