"""QNAP Download Station, over the API its own web page uses.

QNAP publishes no reference for Download Station's task API -- its developer
guide covers search add-ons only
(https://eu1.qnap.com/dev/download-station-addon-developers-guide_v4.pdf).
Everything here therefore comes from three independent clients written
against real NAS units, and only what at least one of them shows is used:

  [GEM]   https://github.com/cyclotron3k/qnap-download_station
          (lib/qnap/download_station.rb) -- every call is a form POST to
          /downloadstation/V4/<App>/<Endpoint>; the session id travels as the
          `sid` form field; Misc/Login takes `user` and `pass`, the password
          Base64-encoded; an `error` above 0 in the JSON answer is a failure;
          README: task_add_url(temp: 'Download', move: 'Multimedia/New', url:).
  [MMM]   https://github.com/flick116/MMM-qnapDownloadStation
          (tested on Download Station 5) -- login at
          /downloadstation/V4/Misc/Login, `sid` read from the answer, tasks at
          /downloadstation/V4/Task/Query with from/limit/type/status/sid, and
          the status filters downloading, seeding, finished, paused, stopped,
          completed, active, inactive and all.
  [QG]    https://github.com/ScalableJS/QuickGet (src/api/schema.d.ts and
          docs/qnap-download-station-capabilities.md, observed on QTS 5 with
          Download Station 5.10) -- Task/AddUrl needs `url`, `temp` and
          `move`, both folders, or it is refused; Task/Query answers
          {data: [...], status, total} with each task's hash, source,
          source_name, state, move and temp; an expired session answers HTTP
          200 with {"error": 5, "reason": "session error"}; folders are
          relative to the shares ("Download"), not paths on the disk.
"""

from __future__ import annotations

import base64
import logging
import re
import threading
import time
from dataclasses import dataclass

import requests

from .downloaders import (
    FIELD, _COMMON, _PATH_MAPPING_FIELDS, _bounded_timeout, _retry_after,
    _stamp_client as _stamp, base_url_for,
)

log = logging.getLogger(__name__)

_LINK = re.compile(r"(?:magnet:\?|https?://)\S+", re.I)

#: [QG]: the task states one may rely on. The status filter names say what
#: a task is doing; these numbers are what the task says about itself.
_STATE_DOWNLOADING = "104"


@dataclass(frozen=True)
class QnapConfig:
    base_url: str
    username: str = ""
    password: str = ""
    move_path: str = "Download"
    temp_path: str = ""
    verify_tls: bool = True
    category: str = "romarr"     # kept for the shared form; DS has no labels
    timeout: int = 30


def _share_folder(value) -> str:
    """A share-relative folder as Download Station expects it: no outer slashes."""
    return str(value or "").strip().strip("/\\")


def _join(folder: str, leaf: str) -> str:
    return f"{folder}/{leaf}" if folder else leaf


def _btih(link: str) -> str:
    """A magnet's infohash in lower case, or "" for anything else."""
    if not str(link or "").lower().startswith("magnet:"):
        return ""
    from .retained_collection import magnet_hash

    try:
        return magnet_hash(link)
    except ValueError:
        return ""


class QnapDownloadStation:
    """QNAP's Download Station, mirroring Synology's: a sid, and a relogin.

    Every call needs a session id from Misc/Login first, and the sid expires
    without saying when -- so a call that comes back with error 5 ("session
    error", [QG]) is retried once behind a fresh login rather than reported
    as a failure.

    Two traps the sources point at:

    **Both folders, every time.** AddUrl without `temp` and `move` is refused
    [QG], so a blank Temporary Folder sends the Move Folder in both.

    **The folders are share names, not disk paths.** Download Station speaks
    of "Download" or "Multimedia/New" [GEM][QG], so a finished task is
    reported as `Download/<name>`. That path means nothing to ROMarr until a
    Remote Path of `Download` is mapped to wherever that share is mounted --
    the importer cannot guess the mount.

    The API never says which task an add created, so the add looks it up
    afterwards by the link it sent, and records Download Station's own task
    hash as the job id when exactly one task matches.
    """

    protocol = "torrent"
    name = "QNAP Download Station"

    #: Download Station's "your sid is stale" answer, not "you failed" [QG].
    _RELOGIN = {5}
    BUSY_FALLBACK = 30.0
    PAGE = 100
    MAX_PAGES = 50
    LOOKUP_SECONDS = 15.0

    def __init__(self, config: QnapConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._sid = ""
        self._added = threading.local()
        self._not_before = 0.0
        self.detail = ""
        self.last_error = ""
        #: Set when `completed` could not ask the NAS at all, so the stalled-
        #: download sweep reads "could not tell" rather than "not there".
        self._last_api_error = False

    #: Download Station's own hash for the task the last `add` created.
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.username)

    def _post(self, endpoint: str, form: dict, *,
              _deadline: float | None = None):
        """One form POST: decoded JSON, or None with `detail` saying why."""
        if time.monotonic() < self._not_before:
            self.detail = "Download Station asked ROMarr to wait; not calling it yet"
            return None
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return None
        url = f"{self._config.base_url.rstrip('/')}/downloadstation/V4/{endpoint}"
        try:
            response = self._session.post(url, data=form, timeout=req_timeout,
                                          verify=self._config.verify_tls)
        except requests.exceptions.SSLError:
            self.detail = ("the NAS's HTTPS certificate was not trusted -- "
                           "turn off Verify TLS Certificate only if it is the "
                           "NAS's own self-signed certificate")
            return None
        except requests.RequestException as err:
            self.detail = f"could not reach the NAS ({err.__class__.__name__})"
            log.warning("QNAP %s failed: %s", endpoint, err.__class__.__name__)
            return None
        status = int(getattr(response, "status_code", 200) or 200)
        if status in (429, 503):
            headers = getattr(response, "headers", None) or {}
            wait = _retry_after(headers.get("Retry-After", ""),
                                self.BUSY_FALLBACK)
            self._not_before = time.monotonic() + wait
            self.detail = (f"the NAS is busy (HTTP {status}); "
                           f"trying again in {int(wait)}s")
            return None
        if status >= 400:
            self.detail = (f"the NAS answered HTTP {status} -- is Download "
                           "Station installed and running?")
            log.warning("QNAP %s: HTTP %s", endpoint, status)
            return None
        try:
            body = response.json()
        except ValueError:
            self.detail = ("the NAS answered with a web page, not Download "
                           "Station's API -- check the port and that Download "
                           "Station is installed")
            log.warning("QNAP %s: the answer was not JSON", endpoint)
            return None
        if not isinstance(body, dict):
            self.detail = "the NAS's answer was not the shape Download Station uses"
            return None
        return body

    @staticmethod
    def _error(body: dict) -> int:
        try:
            return int(body.get("error") or 0)
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _reason(body: dict) -> str:
        text = _LINK.sub("<link>", str(body.get("reason") or "")).strip()
        return f": {text[:200]}" if text else ""

    def _login(self, *, _deadline: float | None = None) -> bool:
        """Obtain a Download Station session id, honoring any probe deadline."""
        # [GEM][MMM]: the password goes Base64-encoded in the `pass` field.
        # Base64 is an encoding, not protection -- which is why the TLS
        # setting matters on any network you do not trust.
        encoded = base64.b64encode(
            str(self._config.password).encode("utf-8")).decode("ascii")
        body = self._post("Misc/Login", {"user": self._config.username,
                                         "pass": encoded},
                          _deadline=_deadline)
        if body is None:
            self._sid = ""
            return False
        sid = str(body.get("sid") or "") if self._error(body) == 0 else ""
        self._sid = sid
        if not sid:
            self.detail = ("Download Station refused the username or password"
                           f"{self._reason(body)}")
            log.warning("QNAP Download Station rejected the credentials "
                        "(error %s)", body.get("error"))
        return bool(sid)

    def _call(self, endpoint: str, form: dict | None = None, *,
              _deadline: float | None = None) -> dict | None:
        """A task API call, retrying a stale session id once [QG]."""
        for attempt in range(2):
            if not self._sid and not self._login(_deadline=_deadline):
                return None
            body = self._post(endpoint, {**(form or {}), "sid": self._sid},
                              _deadline=_deadline)
            if body is None:
                return None
            if self._error(body) in self._RELOGIN and attempt == 0:
                self._sid = ""
                continue
            return body
        return None

    # -- health -----------------------------------------------------------

    def reachable(self) -> bool:
        """Log in and list one task: proves the account and the app both work."""
        if not self.configured:
            self.detail = "no URL or username set"
            return False
        body = self._call("Task/Query", {"from": 0, "limit": 1})
        if body is None:
            return False
        if self._error(body):
            self.detail = (f"Download Station refused the task list"
                           f"{self._reason(body)}")
            return False
        total = body.get("total")
        self.detail = (f"Download Station, {total} task(s)"
                       if isinstance(total, int) else "Download Station")
        return True

    # -- adding -----------------------------------------------------------

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        """Task/AddUrl into the temporary and move folders [GEM][QG]."""
        self._added.job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "QNAP Download Station needs a URL and username"
            return False
        link = str(magnet_or_url or "").strip()
        if not link:
            return False
        move = _share_folder(save_path or self._config.move_path)
        temp = _share_folder(self._config.temp_path) or move
        if not move:
            self.last_error = "QNAP Download Station needs a Move Folder"
            return False
        body = self._call("Task/AddUrl", {"url": link, "temp": temp,
                                          "move": move})
        if body is None or self._error(body):
            if body is not None:
                self.detail = (f"Download Station refused the task"
                               f"{self._reason(body)}")
            self.last_error = self.detail or "Download Station refused the task"
            log.warning("QNAP Download Station refused the task: %s",
                        self.detail)
            return False
        self._added.job_id = self._find_job(link)
        return True

    def _find_job(self, link: str) -> str:
        """The hash of the one task whose source is this link, else "".

        Best effort and bounded: the add has already succeeded, so a slow or
        odd answer here costs only the job id, and the importer then falls
        back to matching the finished task by its name.
        """
        deadline = time.monotonic() + min(float(self._config.timeout),
                                          self.LOOKUP_SECONDS)
        btih = _btih(link)
        matches = set()
        for task in self._tasks("all", _deadline=deadline):
            job = str(task.get("hash") or "").strip()
            # The link it was given back, or -- for a magnet -- a task hash
            # that is the magnet's own infohash, which nothing else can be.
            if job and (str(task.get("source") or "").strip() == link
                        or (btih and job.lower() == btih)):
                matches.add(job)
        return matches.pop() if len(matches) == 1 else ""

    # -- reading ----------------------------------------------------------

    def _tasks(self, status: str | None, *,
               _deadline: float | None = None) -> list[dict]:
        """Every task under one status filter [MMM], page by page."""
        out: list[dict] = []
        for page in range(self.MAX_PAGES):
            form: dict = {"from": page * self.PAGE, "limit": self.PAGE}
            if status:
                form["status"] = status
            body = self._call("Task/Query", form, _deadline=_deadline)
            if body is None or self._error(body):
                self._last_api_error = True
                break
            data = body.get("data")
            if not isinstance(data, list):
                # A page with no list is a failed read, not the end.
                self._last_api_error = True
                break
            if not data:
                break
            out.extend(task for task in data if isinstance(task, dict))
            total = body.get("total")
            if len(data) < self.PAGE or (isinstance(total, int)
                                         and len(out) >= total):
                break
        return out

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Download Station tasks, bounded by `timeout`.

        Asks for the `completed` filter [MMM] and still drops any task whose
        own state says it is downloading [QG]: the filter is the NAS's word,
        the state is the task's.
        """
        self._last_api_error = False
        if not self.configured:
            return []
        deadline = (None if timeout is None
                    else time.monotonic() + max(0.0, float(timeout)))
        out = []
        for task in self._tasks("completed", _deadline=deadline):
            if str(task.get("state")).strip() == _STATE_DOWNLOADING:
                continue
            name = str(task.get("source_name") or "").strip()
            if not name or name in (".", "..") or "/" in name or "\\" in name:
                continue
            folder = _share_folder(task.get("move"))
            if ".." in folder.replace("\\", "/").split("/"):
                continue
            row = {"name": name, "save_path": folder,
                   "content_path": _join(folder, name), "state": "complete"}
            job = str(task.get("hash") or "").strip()
            if job:
                row["id"] = job
            out.append(row)
        return out

    def active_downloads(self) -> list[dict]:
        """Every task, shaped for the stall check.

        Download Station's task list carries no progress the stall check can
        trust, so a task that is not downloading is reported as waiting its
        turn and is never retired as stalled while it is on the NAS. Raises
        when the NAS cannot be read: the stall check reads that as "unknown".
        """
        if not self.configured:
            return []
        self._last_api_error = False
        tasks = self._tasks("all")
        if self._last_api_error:
            raise RuntimeError(self.detail or "QNAP Download Station could not be read")
        rows = []
        for task in tasks:
            job = str(task.get("hash") or "").strip()
            name = str(task.get("source_name") or "").strip()
            if not job and not name:
                continue
            downloading = str(task.get("state")).strip() == _STATE_DOWNLOADING
            # No "hash": the task hash is Download Station's id, not a
            # verified infohash.
            rows.append({"id": job, "name": name,
                         "state": "downloading" if downloading else "queuedDL",
                         "worker_active": downloading, "progress": 0.0,
                         "dlspeed": 0})
        return rows


CLIENT_TYPES = {
    "qnap": {
        "label": "QNAP Download Station",
        "protocol": "torrent",
        # The NAS's web port, which Download Station's API shares.
        "default_port": 8080,
        "fields": _COMMON + [
            FIELD("username", "Username",
                  help="A NAS account allowed to use Download Station."),
            FIELD("password", "Password", "secret"),
            FIELD("move_path", "Move Folder", default="Download",
                  help="Where Download Station puts finished downloads, as "
                       "a shared folder name such as Download or "
                       "Multimedia/Games -- not a path on the disk. Map it "
                       "below with Remote Path."),
            FIELD("temp_path", "Temporary Folder",
                  help="Where downloads sit while in progress, also a shared "
                       "folder name. Blank uses the Move Folder."),
            FIELD("verify_tls", "Verify TLS Certificate", "bool", True,
                  help="Only matters with Use SSL. Turn it off only for the "
                       "NAS's own self-signed certificate on a network you "
                       "trust: the password is merely encoded, not "
                       "encrypted, inside the request."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> QnapDownloadStation:
    """A QNAP Download Station client from a stored configuration row."""
    client = QnapDownloadStation(QnapConfig(
        base_url=base_url_for(cfg),
        username=str(cfg.get("username") or ""),
        password=str(cfg.get("password") or ""),
        move_path=str(cfg.get("move_path") or "Download"),
        temp_path=str(cfg.get("temp_path") or ""),
        verify_tls=bool(cfg.get("verify_tls", True)),
        category=str(cfg.get("category") or "romarr")))
    return _stamp(client, cfg, CLIENT_TYPES["qnap"]["label"])
