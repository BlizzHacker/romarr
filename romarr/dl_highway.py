"""High-Way.me as a file-host link unlocker.

High-Way is a German multi-hoster: give its `load.php` a link on a file host
it supports and it answers with a URL on its own servers. This client takes
file-host links from `hosters.HosterRoute`, records them, and unlocks each
one when the import sweep fetches it.

What its documentation makes this client do:

* **It signs in with the account, not a key.** The documented API has no API
  key: ``apiV2.php?login`` takes the username and password as POST fields and
  answers with a ``PHPSESSID`` cookie that every later call rides on -- the
  same shape as Linksnappy in downloaders.py, so the password is stored as a
  secret field and the session cookie lives in the requests session.
* **The rate limits are tight.** Ten requests a minute for login and account
  calls, thirty a minute (burst 240) for link generation. So the session is
  kept, a failed login is not retried for minutes, `reachable` is answered
  from a one-minute memory, a link whose file is already here is never
  unlocked again, and ROMarr counts its own calls: past ten (or thirty) in a
  minute the call is skipped as "not now" -- never slept on, because a sleep
  would hold the thread every plugin shares on Android.
* **Some links are not ready at once.** For some hosts High-Way first copies
  the file into its own cache and answers with a `cacheStatus` (d, w, q, qn
  while it works) and `retry_in_seconds`. That is "not yet", not failure:
  the job waits, and nothing is asked again before the time it named.
* **`download` may arrive percent-encoded.** The documented sample is
  ``http%3A%2F%2Fsrv300.high-way.me%2F...`` -- fetching that string as a URL
  fails, so it is decoded when it does not already start with a scheme.
* **Its error codes say which failures are final.** 9 (file not found) and
  13 (password needed) will never succeed, so the job is reported failed at
  once. 6 (no or invalid link), 10 (host not supported) and 16 (general
  error) are asked again later but no longer count as "still downloading",
  so the stall timeout can retire the job. The account and maintenance codes
  (3, 4, 5, 8, 11, 12, 14, 15) are waited out; 3 and 5 are shown on the
  status page. 2 (log in again) signs in again once.

No torrent or usenet transfer API is publicly documented (High-Way staff
mention a Bearer-token transfer API in a Torrentio pull request, but its
endpoints are not published), so the row is registered under the ``hoster``
protocol and never captures a torrent grab it would only refuse.

API sources (read 2026-12-12):

* https://high-way.me/threads/highway-api.201/ -- High-Way's own API thread,
  posted by its administrative support: ``apiV2.php`` with ``login``
  (POST ``user``, ``pass``; ``PHPSESSID`` cookie), ``user``, ``hoster``
  (``name``, ``active`` 1/0) and the ``NotLoggedIn``/``UserOrPassInvalid``
  errors; ``load.php?json&link=...`` with ``code`` (0 = no error), ``name``,
  ``download``, ``retry_in_seconds``, the cache fields and status letters,
  and error codes 1-16.
* https://high-way.me/threads/highway-api.201/page-2 -- the December 2024
  rate limits (10 a minute for login and account calls; 30 a minute with a
  burst of 240 for link generation).
* https://documenter.getpostman.com/view/5631083/RWgtTcZj -- High-Way's
  Postman examples: hoster ``name`` values are domains ("1fichier.com"),
  ``code`` is a string, and ``download`` comes percent-encoded.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import requests

from .downloaders import (
    DebridClient,
    DebridConfig,
    FIELD,
    _basename_of,
    _DebridJob,
    _retry_after,
)

log = logging.getLogger(__name__)

KIND = "highway"


@dataclass(frozen=True)
class HighWayConfig(DebridConfig):
    """A High-Way row: the account's username and password, and the save folder."""

    base_url: str = "https://high-way.me"


class HighWay(DebridClient):
    """High-Way.me, unlocking file-host links on the operator's account."""

    #: Not "torrent": `pick_client` hands a torrent grab to the first
    #: configured torrent client, and a row that refuses magnets would fail
    #: every one of them. `HosterRoute` finds it by `takes_hoster_links`.
    protocol = "hoster"
    name = "High-Way"
    LEDGER = ".romarr-highway.json"
    DEFAULT_URL = HighWayConfig.base_url
    DONE_STATE = "unlocked"
    takes_hoster_links = True
    TAKES_NAME = True

    #: Retry-After fallback when a 429 or 503 carries none.
    BACKOFF = 60.0
    #: `reachable` answers from memory for this long: the account calls are
    #: limited to ten a minute and the settings page asks on every visit.
    REACHABLE_TTL = 60.0
    #: Shortest gap between two sign-ins, and the gap after a refused one --
    #: hammering a login with a wrong password helps nobody.
    LOGIN_GAP = 30.0
    BAD_LOGIN_GAP = 600.0
    #: Bounds on the wait a cache answer asks for, and the wait after an
    #: account or maintenance error.
    CACHE_WAIT = (30.0, 900.0)
    BUSY_WAIT = 300.0
    #: Cache states that mean High-Way is still fetching the file itself.
    NOT_READY = frozenset({"d", "w", "q", "qn"})
    #: load.php error codes after which the same link can never succeed:
    #: the job is failed at once, with High-Way's reason.
    FINAL = {"9": "High-Way says the file was not found",
             "13": "High-Way says the file needs a password ROMarr does not have"}
    #: Codes that say this link will not work here (no or invalid link, host
    #: not supported, general error). Asked again later, but left out of
    #: `active_downloads` meanwhile so the stall timeout can retire the job.
    LINK_REFUSED = {"6": "High-Way says the link is missing or invalid",
                    "10": "High-Way does not support this host",
                    "16": "High-Way answered with a general error"}
    #: Codes about the account, shown on the status page; the job waits.
    ACCOUNT = {"3": "the High-Way account has no traffic left",
               "5": "the High-Way premium has expired"}
    #: Requests a minute ROMarr allows itself, under the documented limits:
    #: 10 for login and account calls, 30 for link generation.
    ACCOUNT_CALLS_PER_MINUTE = 10
    LINK_CALLS_PER_MINUTE = 30

    def __init__(self, config, session: requests.Session | None = None):
        super().__init__(config, session)
        self._submission = threading.local()
        self._auth_lock = threading.Lock()
        self._authed = False
        self._login_after = 0.0
        self._cooldown_until = 0.0
        self._window_lock = threading.Lock()
        self._windows: dict[str, deque] = {"account": deque(), "link": deque()}
        self._reach_cache: tuple[float, bool] | None = None
        #: Per link key: when it may be asked about again.
        self._not_before: dict[str, float] = {}
        #: Link keys High-Way refused (host not supported), kept out of
        #: `active_downloads` so the stall timeout can retire them.
        self._refused: dict[str, str] = {}
        self.detail = ""

    @property
    def configured(self) -> bool:
        return bool(self._config.username and self._config.password
                    and self._config.save_path)

    @property
    def last_job_id(self) -> str:
        """Queue identity from this thread's most recent submission."""
        return getattr(self._submission, "job_id", "")

    @property
    def last_error(self) -> str:
        """Why this thread's last submission was refused, in plain words."""
        return getattr(self._submission, "error", "")

    def _refuse(self, reason: str) -> bool:
        self._submission.job_id = ""
        self._submission.error = reason
        return False

    # -- talking to the service ---------------------------------------------

    def _headers(self) -> dict:
        # The session cookie from the login is the credential.
        return {}

    def _within_budget(self, path: str) -> bool:
        """Whether one more call fits this minute's budget; counts it if so.

        Over budget is "not now", not a wait: a sleep here would hold the
        thread every other plugin shares on Android.
        """
        bucket = "link" if path.startswith("/load.php") else "account"
        limit = (self.LINK_CALLS_PER_MINUTE if bucket == "link"
                 else self.ACCOUNT_CALLS_PER_MINUTE)
        now = time.monotonic()
        with self._window_lock:
            window = self._windows[bucket]
            while window and now - window[0] >= 60.0:
                window.popleft()
            if len(window) >= limit:
                return False
            window.append(now)
            return True

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 data: dict | None = None, lenient: bool = False):
        """One bounded call; the decoded JSON object, or None on any failure.

        Never raises: a timeout, a refused connection, an HTML page or a 429
        comes back as None with `_last_api_error` set. A bare 401 or 403 comes
        back as ``{"error": "HTTP 401"}`` so callers read it like the
        documented JSON errors. With `lenient`, a JSON answer that is not an
        object (the login's success body is not documented) reads as ``{}``.
        """
        if self._probe_timed_out():
            return None
        if time.monotonic() < self._cooldown_until or not self._within_budget(path):
            self._last_api_error = True
            return None
        kwargs = {"headers": self._headers(), "timeout": self._request_timeout()}
        if params:
            kwargs["params"] = params
        if data is not None:
            kwargs["data"] = data
        send = self._session.post if method == "POST" else self._session.get
        where = path.split("?")[0]
        try:
            response = send(f"{self._config.base_url}{path}", **kwargs)
        except requests.RequestException as err:
            # The class name only: a requests error can quote the URL, and a
            # load.php URL carries the file-host link.
            self._last_api_error = True
            log.warning("%s %s failed: %s", self.name, where, err.__class__.__name__)
            return None
        status = getattr(response, "status_code", 0)
        if status in (429, 503):
            headers = getattr(response, "headers", None) or {}
            wait = _retry_after(headers.get("Retry-After", ""), self.BACKOFF)
            self._cooldown_until = time.monotonic() + wait
            self._last_api_error = True
            log.warning("%s asked ROMarr to slow down; waiting %.0fs", self.name, wait)
            return None
        if status in (401, 403):
            self._last_api_error = True
            return {"error": f"HTTP {status}"}
        try:
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as err:
            self._last_api_error = True
            log.warning("%s %s failed: %s", self.name, where, err.__class__.__name__)
            return None
        if isinstance(body, dict):
            return body
        if lenient:
            return {}
        # `[]` is what the API answers a call that named nothing.
        self._last_api_error = True
        return None

    @staticmethod
    def _session_lost(body) -> bool:
        """Whether an answer says the session ended and a new login is due."""
        if not isinstance(body, dict):
            return False
        return (str(body.get("error") or "") in ("NotLoggedIn", "HTTP 401", "HTTP 403")
                or str(body.get("code", "")).strip() == "2")

    def _login(self) -> bool:
        """Sign in once and keep the session; never more often than LOGIN_GAP.

        Only the failure answer is documented (``{"error":
        "UserOrPassInvalid"}``), so anything else from a 2xx counts as signed
        in, and `reachable` confirms it with `user`'s documented `loggedin`.
        """
        with self._auth_lock:
            if self._authed:
                return True
            now = time.monotonic()
            if now < self._login_after:
                return False
            self._login_after = now + self.LOGIN_GAP
            body = self._request("POST", "/apiV2.php?login", lenient=True,
                                 data={"user": self._config.username,
                                       "pass": self._config.password})
            if body is None:
                return False
            error = str(body.get("error") or "")
            if error in ("UserOrPassInvalid", "HTTP 401", "HTTP 403") or (
                    not error and _says_no(body.get("loggedin"))):
                self._login_after = now + self.BAD_LOGIN_GAP
                self.detail = "High-Way refused the username or password"
                log.warning("%s sign-in refused", self.name)
                return False
            if error:
                self.detail = f"High-Way did not sign in: {error[:80]}"
                log.warning("%s sign-in failed: %s", self.name, error[:80])
                return False
            self._authed = True
            self.detail = ""
            return True

    def _signed_out(self) -> None:
        """The session ended on High-Way's side; the next call signs in again."""
        with self._auth_lock:
            self._authed = False

    def _api(self, query: str):
        """`apiV2.php?<query>`, signing in again once if the session ended."""
        for attempt in (1, 2):
            if not self._login():
                return None
            body = self._request("GET", f"/apiV2.php?{query}")
            if self._session_lost(body):
                self._signed_out()
                if attempt == 1:
                    continue
                return None
            return body
        return None

    def reachable(self) -> bool:
        """Signed in, and `user` names the account."""
        if not self.configured:
            return False
        cached = self._reach_cache
        if cached is not None and time.monotonic() - cached[0] < self.REACHABLE_TTL:
            return cached[1]
        body = self._api("user")
        user = body.get("user") if isinstance(body, dict) else None
        ok = (isinstance(user, dict) and user.get("id") not in (None, "")
              and not _says_no(body.get("loggedin")))
        if ok:
            premium = body.get("premium", user.get("premium"))
            self.detail = ("signed in, but the account has no premium; High-Way "
                           "unlocks file-host links with premium traffic"
                           if _says_no(premium) else "")
        self._reach_cache = (time.monotonic(), ok)
        return ok

    def _host_domains(self) -> frozenset:
        """The domains High-Way lists as working (`active` 1)."""
        body = self._api("hoster")
        hosters = body.get("hoster") if isinstance(body, dict) else None
        out = set()
        for spec in hosters if isinstance(hosters, list) else []:
            if not isinstance(spec, dict):
                continue
            domain = str(spec.get("name") or "").strip().lower()
            if "." not in domain:
                continue
            if _says_no(spec.get("active")):
                continue
            out.add(domain)
        return frozenset(out)

    # -- handing over a link --------------------------------------------------

    @staticmethod
    def _key(url: str) -> str:
        return "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        """Record a file-host link; `completed` unlocks it with load.php."""
        del save_path
        self._submission.job_id = ""
        self._submission.error = ""
        if not self.configured:
            return self._refuse("High-Way needs a username, a password and a save path.")
        url = str(magnet_or_url or "")
        if not self._is_hoster_link(url):
            return self._refuse("High-Way takes file-host links only; send torrents "
                                "to a torrent client or a debrid service.")
        key = self._key(url)
        title = str(name or "").strip() or _basename_of(url)
        if not self._remember(key, link=url, name=title):
            return self._refuse("ROMarr could not save the High-Way job.")
        self._submission.job_id = f"highway:{key}"
        return True

    def _job_id_for_entry(self, entry) -> str:
        return f"highway:{self._entry_id(entry)}"

    def _finished(self) -> list[_DebridJob]:
        """Every recorded link that has not failed for good.

        Staged under its own id, so two grabs that share a title cannot
        write into each other's folder.
        """
        out = []
        for entry in self._ours():
            if not self._is_hoster_entry(entry) or entry.get("failed"):
                continue
            key = self._entry_id(entry)
            out.append(_DebridJob(
                name=str(entry.get("name") or key), links=[str(entry["link"])],
                job_id=f"highway:{key}", folder=f"highway-{key[5:] or 'link'}"))
        return out

    def failed_jobs(self) -> list[dict]:
        """Links High-Way said can never be fetched (file gone, password).

        The base reports only collection selections; reporting these too
        fails the grab now, with High-Way's reason, instead of after the
        stall timeout.
        """
        if not self.configured:
            return []
        return [{"id": f"highway:{self._entry_id(e)}", "name": str(e.get("name") or ""),
                 "detail": str(e["failed"]), "release_fault": True, "scope": ""}
                for e in self._ours() if self._is_hoster_entry(e) and e.get("failed")]

    def active_downloads(self) -> list[dict]:
        """Recorded links, less the ones High-Way refused outright.

        Waiting on High-Way's cache, its traffic limits or its maintenance is
        "still coming"; a host it does not support is not, and is left out
        so the stall timeout can retire it.
        """
        if not self.configured:
            return []
        try:
            jobs = self._finished()
        except Exception:
            return []
        return [{"id": job.job_id, "name": job.name, "worker_active": True,
                 "progress": 1.0}
                for job in jobs if job.job_id.split(":", 1)[-1] not in self._refused]

    # -- fetching -------------------------------------------------------------

    def _load(self, url: str):
        """`load.php?json&link=...`, signing in again once if asked to."""
        for attempt in (1, 2):
            if not self._login():
                return None
            body = self._request("GET", "/load.php?json", params={"link": url})
            if self._session_lost(body):
                self._signed_out()
                if attempt == 1:
                    continue
                return None
            return body
        return None

    def _resolve(self, link) -> tuple[str, str]:
        """load.php's `download` for one link, or ("", "") for not yet / never."""
        url = str(link or "")
        key = self._key(url)
        now = time.monotonic()
        if now < self._not_before.get(key, 0.0):
            return "", ""
        body = self._load(url)
        if body is None:
            return "", ""
        code = str(body.get("code", "")).strip()
        cache = str(body.get("cacheStatus") or "").strip().lower()
        download = _plain_url(body.get("download"))
        if cache in self.NOT_READY or (str(body.get("status") or "").lower() == "retry"
                                       and not download):
            low, high = self.CACHE_WAIT
            self._not_before[key] = now + _bounded(body.get("retry_in_seconds"), low, high)
            return "", ""
        if code in ("", "0") and download:
            self._not_before.pop(key, None)
            self._refused.pop(key, None)
            name = os.path.basename(str(body.get("name") or "").replace("\\", "/")).strip()
            return (name or _basename_of(download)), download
        if code in self.FINAL:
            self._update_entry(key, None, failed=self.FINAL[code])
            return "", ""
        if code in self.LINK_REFUSED:
            self._refused[key] = self.LINK_REFUSED[code]
        elif code in self.ACCOUNT:
            self.detail = self.ACCOUNT[code]
        elif code == "1":
            self._signed_out()
            with self._auth_lock:
                self._login_after = now + self.BAD_LOGIN_GAP
            self.detail = "High-Way refused the username or password"
        self._not_before[key] = now + self.BUSY_WAIT
        log.warning("%s could not unlock a link yet (code %s)", self.name, code or "none")
        return "", ""

    def _fetch_links(self, links: list, target, *, fetch=True) -> bool:
        """Do not unlock a link again once its file is here.

        The base resolves before it looks at the disk, which would spend one
        of thirty link generations a minute on every finished job, every sweep.
        """
        if fetch and links:
            recorded = self._recorded_links_for(target)
            names = [recorded.get(self._link_key(link), "") for link in links]
            if (all(names)
                    and len({os.path.normcase(n) for n in names}) == len(names)
                    and all((Path(target) / n).is_file() for n in names)):
                return True
        return super()._fetch_links(links, target, fetch=fetch)


def _plain_url(value) -> str:
    """A usable http(s) URL from load.php's `download`, decoding it if needed."""
    text = str(value or "").strip()
    if not text.lower().startswith(("https://", "http://")):
        text = unquote(text)
    return text if text.lower().startswith(("https://", "http://")) else ""


def _says_no(flag) -> bool:
    """A documented 1/0 flag (`loggedin`, `premium`, `active`) that says no.

    The API writes these as numbers or strings; absent is not "no".
    """
    return flag is not None and str(flag).strip().lower() in ("0", "false", "")


def _bounded(value, low: float, high: float) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, seconds))


CLIENT_TYPES = {
    KIND: {
        "label": "High-Way",
        "protocol": "hoster",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name"),
            FIELD("enable", "Enable", "bool", True),
            # High-Way's documented API has no API key: it signs in with the
            # account and answers with a session cookie, like Linksnappy.
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("save_path", "Save Path", default="/downloads/highway",
                  help="High-Way unlocks file-host links (1fichier, Rapidgator…) on "
                       "your account; ROMarr downloads the result into here and "
                       "imports from it. Magnets go to a torrent client."),
        ],
    },
}


def build(cfg: dict, *, data_dir: str = ""):
    """A High-Way client from a stored row, as build_client builds debrid rows.

    A cloud service has no host or port, so like every debrid branch of
    build_client this uses the service's own URL rather than base_url_for.
    """
    del data_dir
    client = HighWay(HighWayConfig(
        api_token="",
        save_path=str(cfg.get("save_path") or ""),
        base_url=HighWay.DEFAULT_URL,
        username=str(cfg.get("username") or ""),
        password=str(cfg.get("password") or "")))
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or CLIENT_TYPES[KIND]["label"]
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client
