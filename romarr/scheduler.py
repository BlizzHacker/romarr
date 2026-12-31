"""The clock. Everything ROMarr does on its own schedule goes through here.

Until now ROMarr only acted when asked: a search happened when somebody typed
one, and "Import completed downloads automatically" was a checkbox that
nothing read. Every other *arr -- and Questarr, which is where the pressure
to fix this came from -- runs its acquisition on a clock: completed downloads
are imported within a minute, the Wanted list is re-searched on an interval,
and the indexers' RSS feeds are watched between searches so a release that
appears an hour after you asked is grabbed an hour after it appears, not a
fortnight later when the next manual search happens to run.

One thread, not one per job. The jobs are all short and none may overlap
itself, so a single loop that asks "who is due" every tick is simpler to
reason about and impossible to leak. A job that raises is recorded and
rescheduled, never dropped: the scheduler surviving its jobs is the whole
point of having one.

Intervals are read through a callable at every tick rather than captured at
registration, so changing a setting applies at the next tick without a
restart. An interval of zero means "off", which is how a checkbox disables a
job without the scheduler needing to know checkboxes exist.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

log = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RetryJobSoon(Exception):
    """Defer a job without consuming its regular interval."""

    def __init__(self, message: str, *, delay: float = 0):
        super().__init__(message)
        self.delay = delay


@dataclass
class Job:
    """One recurring task and what happened last time it ran."""

    name: str            # the command name, e.g. "RssSync"
    label: str           # what the Tasks page shows
    interval: object     # () -> seconds between runs; 0 or less disables
    run: object          # () -> str, a one-line summary for the Tasks page
    last_run: str = ""
    last_result: str = ""
    last_error: str = ""
    #: monotonic time of the last start, so due-ness never trusts wall-clock
    #: changes (a container whose clock steps at boot would otherwise fire
    #: everything at once, or nothing for hours).
    #:
    #: None means never run, and that is deliberately not 0.0. `time.monotonic`
    #: counts from boot on Linux, so 0.0 is "when this machine started" rather
    #: than "long ago": on a freshly booted host `monotonic() - 0.0` is a few
    #: seconds, and every job whose interval exceeds the uptime looked NOT due.
    #: A daily job therefore did not run until the host had been up a day, and
    #: on a long-lived workstation the same code looked correct because
    #: monotonic was already large. That is why this only ever failed in CI.
    _last_started: float | None = field(default=None, repr=False)
    _retry_at: float | None = field(default=None, repr=False)
    _delayed_retries: int = field(default=0, repr=False)
    _run_lock: object = field(default_factory=threading.Lock, repr=False, compare=False)


class Scheduler:
    """Runs registered jobs when they are due, one at a time."""

    #: How often the loop wakes to check for due jobs. Fine-grained enough
    #: that a one-minute job runs roughly every minute; coarse enough to cost
    #: nothing.
    TICK = 15.0
    #: Return to the normal interval if a cooldown keeps deferring the job.
    MAX_DELAYED_RETRIES = 3

    def __init__(self, paused=lambda: False):
        #: Asked before each job that is due; while true none starts by itself.
        self._paused = paused
        self._jobs: list[Job] = []
        self._workers: dict[str, tuple[float, object, threading.Event]] = {}
        self._worker_threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def add(self, name: str, label: str, interval, run) -> Job:
        job = Job(name=name, label=label, interval=interval, run=run)
        self._jobs.append(job)
        return job

    def add_worker(self, name: str, interval: float, run) -> None:
        """Register an independent background worker that does not share the main loop.

        Used for I/O work like fetching queued ROM Hub / Direct HTTP downloads
        so a long MissingGameSearch or ImportCompleted run never starves them (#918).
        """
        self._workers[name] = (max(1.0, float(interval)), run, threading.Event())

    def wake_worker(self, name: str) -> None:
        """Wake a background worker immediately (e.g. after queueing a new job)."""
        worker = self._workers.get(name)
        if worker is not None:
            worker[2].set()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="romarr-scheduler", daemon=True)
        self._thread.start()
        for name, (interval, run, wake) in self._workers.items():
            thread = threading.Thread(
                target=self._worker_loop,
                args=(name, interval, run, wake),
                name=f"romarr-worker-{name}",
                daemon=True,
            )
            self._worker_threads.append(thread)
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        for _interval, _run, wake in self._workers.values():
            wake.set()

    def _worker_loop(self, name: str, interval: float, run, wake: threading.Event) -> None:
        while not self._stop.is_set():
            wake.wait(interval)
            wake.clear()
            if self._stop.is_set() or self._paused():
                continue
            try:
                run()
            except Exception as exc:  # noqa: BLE001 - worker must survive errors
                log.warning("background worker %s failed: %s", name, exc)

    # -- the loop ------------------------------------------------------------

    def _loop(self) -> None:
        # First pass waits one full tick rather than firing everything at
        # boot: the service is still wiring clients and libraries, and a
        # search storm during startup is how a slow Prowlarr makes ROMarr
        # look hung.
        while not self._stop.wait(self.TICK):
            for job in self._jobs:
                self._run_scheduled(job)

    def _run_scheduled(self, job: Job) -> None:
        if not job._run_lock.acquire(blocking=False):
            return
        try:
            if self._due(job) and not self._paused():
                self._run(job)
        finally:
            job._run_lock.release()

    def _due(self, job: Job) -> bool:
        try:
            seconds = float(job.interval() or 0)
        except Exception:
            return False
        if seconds <= 0:
            return False
        if job._retry_at is not None:
            return time.monotonic() >= job._retry_at
        if job._last_started is None:
            # Never run. Due now, whatever the interval and however long this
            # host has been up.
            return True
        return (time.monotonic() - job._last_started) >= seconds

    def _run(self, job: Job) -> None:
        previous_start = job._last_started
        job._last_started = time.monotonic()
        job.last_run = _now_iso()
        try:
            job.last_result = str(job.run() or "done")
            job.last_error = ""
        except RetryJobSoon as exc:
            if exc.delay <= 0 or job._delayed_retries < self.MAX_DELAYED_RETRIES:
                job._last_started = previous_start
                if exc.delay > 0:
                    job._retry_at = time.monotonic() + exc.delay
                    job._delayed_retries += 1
                job.last_result = str(exc)
                job.last_error = ""
                return
            job.last_error = str(exc)
            job.last_result = ""
        except Exception as exc:
            # The job failed; the scheduler must not. Recorded where the
            # Tasks page can show it, because a job that fails silently on a
            # timer is a feature that "sometimes doesn't work".
            job.last_error = f"{exc.__class__.__name__}: {exc}"
            job.last_result = ""
            log.warning("scheduled %s failed: %s", job.name, job.last_error)
        job._retry_at = None
        job._delayed_retries = 0

    # -- surface -------------------------------------------------------------

    def run_now(self, name: str) -> dict | None:
        """Run one job immediately, for the Tasks page's Run button."""
        for job in self._jobs:
            if job.name == name:
                with job._run_lock, self._lock:
                    self._run(job)
                    return self.describe(job)
        return None

    def describe(self, job: Job) -> dict:
        try:
            seconds = float(job.interval() or 0)
        except Exception:
            seconds = 0
        return {
            "name": job.name,
            "label": job.label,
            "interval_seconds": int(seconds),
            "enabled": seconds > 0,
            "last_run": job.last_run,
            "last_result": job.last_result,
            "last_error": job.last_error,
        }

    def status(self) -> list[dict]:
        return [self.describe(j) for j in self._jobs]


# -- backoff -----------------------------------------------------------------

#: The ladder an unfound Wanted item climbs. A title searched five minutes
#: ago is not searched again on the next sweep; one that has failed for
#: months is tried weekly, not hourly. Radarr calls the same idea
#: "re-search backoff"; the numbers here are hours.
BACKOFF_HOURS = (0, 4, 8, 24, 48, 96, 168)


def next_search_due(attempts: int, last_searched: str) -> bool:
    """Whether a Wanted item has waited out its backoff.

    `attempts` is how many automatic searches have failed; `last_searched`
    is when the most recent one ran (ISO, UTC). An item never searched is
    always due.
    """
    if not last_searched:
        return True
    hours = BACKOFF_HOURS[min(attempts, len(BACKOFF_HOURS) - 1)]
    try:
        last = datetime.fromisoformat(last_searched)
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    waited = (datetime.now(timezone.utc) - last).total_seconds() / 3600
    return waited >= hours
