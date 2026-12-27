"""pyLoad-ng (pyLoad 0.5), driven over its HTTP API.

pyLoad grew its API in two generations inside the 0.5 line, and they want
credentials and arguments in different shapes. Newer builds take an API key
in a header and a JSON body; older ones take HTTP basic auth and Python
literals. ROMarr picks the shape from what the user typed: an API key means
the newer API, a username the older one. Every call, field and status below
is taken from these sources; the bracketed tags are cited again where each
one is used:

  [PYPI]    https://pypi.org/project/pyload-ng/ -- the web interface and API
            listen on port 8000; the default login is pyload / pyload; the
            API is described at <base>/api/ (Swagger) and
            <base>/api/openapi.json.
  [WIKI]    https://github.com/pyload/pyload/wiki/How-to-access-the-API --
            one call per URL, /api/<method>, with JSON-encoded arguments.
  [BP-OLD]  https://www.github.com/pyload/pyload/blob/c035714c0596b704b11af0f8a669352f128ad2d9/src/pyload/webui/app/blueprints/api_blueprint.py
            -- older 0.5 builds: HTTP basic auth (or form fields u and p) on
            every call; every query and form value is passed through
            urllib.parse.unquote and then ast.literal_eval; an unauthorised
            call answers 401 {"error": "Unauthorized"}; a call that returns
            None answers true.
  [BP]      https://github.com/pyload/pyload/blob/develop/src/pyload/webui/app/blueprints/api_blueprint.py
            -- current builds: /api/<func> on GET or POST behind apikey_auth
            and rate_limit(count=100, period=60); /api/login and /api/logout
            are gone; a JSON body is handed to the call as keyword arguments
            untouched, while query and form values are unquoted and parsed
            ("true"/"false" become bools, else literal_eval, else the plain
            string); a call made with the wrong HTTP method answers 405; no
            credentials answer 401.
  [HELPERS] https://github.com/pyload/pyload/blob/develop/src/pyload/webui/app/helpers.py
            -- apikey_auth reads the X-API-Key header and a key starts with
            "pl_"; a bad key answers 401 {"error": ...}; rate_limit answers
            429 with a Retry-After header and {"error": "Rate limit exceeded",
            "retry_after": ...}.
  [API]     https://github.com/pyload/pyload/blob/develop/src/pyload/core/api/__init__.py
            -- the method each call takes (@get / @post): get_server_version
            GET -> str; status_downloads GET -> [DownloadInfo]; add_package
            POST (name, links, dest=Destination.QUEUE) -> int;
            get_queue_data GET -> [PackageData], "very expensive";
            delete_packages POST (package_ids); get_config_value GET
            (category, option, section="core"), which needs the SETTINGS
            permission.
  [DATA]    https://github.com/pyload/pyload/blob/develop/src/pyload/core/datatypes/data.py
            -- PackageData {pid, name, folder, site, password, dest, order,
            linksdone, sizedone, sizetotal, linkstotal, links: [FileData],
            fids}; FileData {fid, url, name, plugin, size, format_size,
            status, statusmsg, package_id, error, order}; DownloadInfo {fid,
            name, speed, eta, ..., package_id, package_name, ...}.
  [ENUMS]   https://github.com/pyload/pyload/blob/develop/src/pyload/core/datatypes/enums.py
            -- DownloadStatus: FINISHED 0, OFFLINE 1, ONLINE 2, QUEUED 3,
            SKIPPED 4, WAITING 5, TEMPOFFLINE 6, STARTING 7, FAILED 8,
            ABORTED 9, DECRYPTING 10, CUSTOM 11, DOWNLOADING 12, PROCESSING
            13, UNKNOWN 14.
  [OSV]     https://osv.dev/vulnerability/GHSA-r44w-v6gf-x3p6 -- the key as
            it is sent: `curl -H "X-API-Key: pl_..."
            http://127.0.0.1:8000/api/...`.
  [CFG]     https://github.com/linuxserver/docker-pyload-ng/blob/main/root/defaults/pyload.cfg
            -- section `general`: `folder storage_folder : "Download Folder"
            = /downloads` and `bool folder_per_package : "Create folder for
            each package" = True`; section `webui`: port 8000.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from .downloaders import (
    FIELD, _COMMON, _PATH_MAPPING_FIELDS, _bounded_timeout, _retry_after,
    _safe_stem, base_url_for,
)
from .downloaders import _checkbox as _flag
from .downloaders import _count as _int
from .downloaders import _remote_absolute as _absolute
from .downloaders import _remote_join as _join_remote
from .downloaders import _remote_path_ok
from .downloaders import _service_text as _clean
from .downloaders import _stamp_client as _stamp

log = logging.getLogger(__name__)

KIND = "pyload"

#: [PYPI], [CFG]: the web interface's port, which also serves the API.
DEFAULT_PORT = 8000

#: Marks a package as ROMarr's: pyLoad has no labels, so the package name
#: carries it. pyLoad names a package's folder after the package when
#: "Create folder for each package" is on [CFG], so the same marker also keeps
#: two grabs of one title out of one folder.
_TOKEN = re.compile(r"\[romarr-([0-9a-f]{8})\]")


# DownloadStatus [ENUMS], grouped by what ROMarr does with them.
FINISHED, OFFLINE, SKIPPED = 0, 1, 4
_DONE = frozenset({FINISHED, SKIPPED})
#: OFFLINE, FAILED, ABORTED: pyLoad has stopped trying.
_DEAD = frozenset({OFFLINE, 8, 9})
#: STARTING, DECRYPTING, DOWNLOADING, PROCESSING: work is happening now.
_RUNNING = frozenset({7, 10, 12, 13})
#: Every other status (ONLINE, QUEUED, WAITING, TEMPOFFLINE, CUSTOM, UNKNOWN)
#: is a link waiting for its turn, a host's wait time or a retry.
_NAMES = {
    "finished": 0, "offline": 1, "online": 2, "queued": 3, "skipped": 4,
    "waiting": 5, "tempoffline": 6, "starting": 7, "failed": 8,
    "aborted": 9, "decrypting": 10, "custom": 11, "downloading": 12,
    "processing": 13, "unknown": 14,
}


@dataclass(frozen=True)
class PyLoadConfig:
    base_url: str
    api_key: str = ""            # newer builds [HELPERS]
    username: str = ""           # older builds [BP-OLD]
    password: str = ""
    save_path: str = ""          # pyLoad's Download Folder; blank = ask it
    hoster_links: bool = True
    timeout: int = 30


def _status(value) -> int:
    """A DownloadStatus as a number [ENUMS], whichever way it was written."""
    if isinstance(value, bool):
        return 14
    if isinstance(value, int):
        return value
    text = str(value or "").strip().lower()
    if text.isdigit():
        return int(text)
    return _NAMES.get(text, 14)


def _literal(value) -> str:
    """One argument in the shape query and form values must take.

    pyLoad unquotes such a value once more after the web server already
    has, and then reads it as a Python literal [BP-OLD] [BP]. JSON for a
    string, a number or a list of them is a valid Python literal; the extra
    unquote is answered by escaping every "%" beforehand, or a link holding
    %20 would arrive holding a space.
    """
    return json.dumps(value).replace("%", "%25")


class PyLoad:
    """A pyLoad-ng download manager.

    It takes direct links and file-host links alike: pyLoad's host plugins,
    and any premium accounts the user gave it, fetch the file.
    """

    protocol = "direct"
    name = "pyLoad"
    TAKES_NAME = True
    #: Seconds a listing is reused. get_queue_data is the API's own "very
    #: expensive" call [API], and the API allows 100 calls a minute [BP].
    SNAPSHOT_TTL = 10.0

    def __init__(self, config: PyLoadConfig, session=None):
        self._config = config
        self._base = str(config.base_url or "").rstrip("/")
        self._session = session or requests.Session()
        self.detail = ""
        self.last_error = ""
        self.last_job_id = ""
        self._last_api_error = False
        self._cool_until = 0.0
        self._lock = threading.Lock()
        self._cache: tuple[float, list, dict] | None = None
        self._storage_folder = ""

    # -- configuration -------------------------------------------------------

    @property
    def configured(self) -> bool:
        """An address and some way to sign in: an API key or a username."""
        return bool(self._base and (self._config.api_key or self._config.username))

    @property
    def takes_hoster_links(self) -> bool:
        """Whether the file-host route may hand pyLoad a host's page link.

        Read by hosters.HosterRoute. pyLoad resolves those links with its own
        host plugins; turning this off keeps it to ready-made file URLs.
        """
        return bool(self._config.hoster_links)

    @property
    def _keyed(self) -> bool:
        return bool(self._config.api_key)

    # -- transport -------------------------------------------------------------

    def _api(self, method: str, *, post: bool = False, args: dict | None = None,
             deadline: float | None = None):
        """One API call: (ok, value, reason). Never raises.

        With an API key the key rides in X-API-Key [HELPERS] [OSV] and a POST
        sends its arguments as a JSON body, which current builds take as they
        are [BP]. Without one, basic auth is sent and every argument goes as a
        Python literal in the query or form [BP-OLD]. Reads are GETs and
        writes POSTs: current builds refuse a call made with the other method
        with a 405 [API] [BP], and older builds take either [BP-OLD].
        """
        if not self._base:
            return False, None, "no address is set"
        now = time.monotonic()
        if now < self._cool_until:
            return False, None, (f"asked to slow down; trying again in "
                                 f"{int(self._cool_until - now) + 1} s")
        timeout = _bounded_timeout(self._config.timeout, deadline)
        if timeout is None:
            return False, None, "ran out of time"
        url = f"{self._base}/api/{method}"
        kwargs: dict = {"timeout": timeout}
        if self._keyed:
            kwargs["headers"] = {"X-API-Key": self._config.api_key}
        else:
            kwargs["auth"] = (self._config.username, self._config.password)
        args = args or {}
        if post:
            if self._keyed:
                kwargs["json"] = args
            else:
                kwargs["data"] = {k: _literal(v) for k, v in args.items()}
        elif args:
            kwargs["params"] = {k: _literal(v) for k, v in args.items()}
        try:
            response = (self._session.post if post else self._session.get)(url, **kwargs)
        except requests.Timeout:
            return False, None, "timed out"
        except (requests.RequestException, ValueError, OSError) as err:
            return False, None, f"could not connect ({type(err).__name__})"
        status = int(getattr(response, "status_code", 0) or 0)
        try:
            body = response.json()
            parsed = True
        except ValueError:
            body, parsed = None, False
        if status == 429:
            # [HELPERS]: Retry-After, and the same number in the body.
            headers = getattr(response, "headers", None) or {}
            hint = headers.get("Retry-After", "")
            if not hint and isinstance(body, dict):
                hint = str(body.get("retry_after") or "")
            self._cool_until = time.monotonic() + _retry_after(hint, 60.0)
            return False, None, "rate limited (HTTP 429)"
        if status == 401 or status == 403:
            return False, None, self._auth_hint(status)
        if status == 404:
            return False, None, (f"pyLoad has no {method} call (HTTP 404); ROMarr "
                                 "speaks the pyLoad-ng 0.5 API")
        if status == 405:
            return False, None, (f"pyLoad refused the HTTP method for {method} "
                                 "(HTTP 405)")
        if status != 200:
            error = body.get("error") if isinstance(body, dict) else ""
            return False, None, f"HTTP {status}" + (f" {_clean(error)}" if error else "")
        if not parsed:
            return False, None, ("answered with a web page instead of JSON; check "
                                 "the address, port and URL Base")
        return True, body, ""

    def _auth_hint(self, status: int) -> str:
        if self._keyed:
            hint = ("check the API key" + ("" if self._config.api_key.startswith("pl_")
                                           else "; pyLoad's keys start with pl_"))
            return f"pyLoad refused the API key (HTTP {status}); {hint}"
        return (f"pyLoad refused the username and password (HTTP {status}); newer "
                "pyLoad builds take an API key (it starts with pl_) instead")

    # -- listing ---------------------------------------------------------------

    def _snapshot(self, deadline: float | None = None, *, fresh: bool = False):
        """(ok, ROMarr's packages, {pid: (speed, eta)}), briefly cached."""
        with self._lock:
            cached = self._cache
        if (not fresh and cached is not None
                and time.monotonic() - cached[0] < self.SNAPSHOT_TTL):
            self._last_api_error = False
            return True, cached[1], cached[2]
        ok, queue, reason = self._api("get_queue_data", deadline=deadline)
        if ok and not isinstance(queue, list):
            ok, reason = False, "answered with an unexpected queue"
        if not ok:
            self._last_api_error = True
            self.detail = f"pyLoad: {reason}"
            return False, [], {}
        packages = [p for p in queue
                    if isinstance(p, dict) and _TOKEN.search(str(p.get("name") or ""))]
        speeds: dict[int, tuple[int, int]] = {}
        if any(self._classify(p) == "running" for p in packages):
            # Speed and time left live in status_downloads, not the queue
            # [API] [DATA]. Without them the queue page shows no speed, which
            # is not worth failing the listing over.
            got, live, _ = self._api("status_downloads", deadline=deadline)
            for info in live if got and isinstance(live, list) else []:
                if not isinstance(info, dict):
                    continue
                pid = _int(info.get("package_id", info.get("packageID")))
                speed, eta = speeds.get(pid, (0, 0))
                speeds[pid] = (speed + _int(info.get("speed")),
                               max(eta, _int(info.get("eta"))))
        with self._lock:
            self._cache = (time.monotonic(), packages, speeds)
        self._last_api_error = False
        return True, packages, speeds

    def _forget_snapshot(self) -> None:
        with self._lock:
            self._cache = None

    @staticmethod
    def _links(package: dict) -> list[dict]:
        return [link for link in package.get("links") or [] if isinstance(link, dict)]

    def _classify(self, package: dict) -> str:
        """complete, running, waiting, failed or empty, from its links' statuses.

        A package is complete only when every link finished or was skipped
        and at least one finished; one dead link makes it failed, but only
        once nothing else in it is still moving.
        """
        statuses = [_status(link.get("status")) for link in self._links(package)]
        if not statuses:
            return "empty"
        if any(s in _RUNNING for s in statuses):
            return "running"
        if any(s not in _DONE and s not in _DEAD for s in statuses):
            return "waiting"
        if any(s in _DEAD for s in statuses):
            return "failed"
        return "complete" if FINISHED in statuses else "failed"

    def _storage(self, deadline: float | None = None) -> str:
        """pyLoad's Download Folder, as pyLoad sees it.

        The configured one wins. Otherwise it is read once from pyLoad
        (`general` / `storage_folder` [CFG] through get_config_value [API]),
        which needs a pyLoad user allowed to read settings.
        """
        configured = str(self._config.save_path or "").strip()
        if configured:
            return configured
        if self._storage_folder:
            return self._storage_folder
        ok, value, reason = self._api(
            "get_config_value", args={"category": "general", "option": "storage_folder"},
            deadline=deadline)
        folder = str(value or "").strip() if ok and isinstance(value, str) else ""
        if not _remote_path_ok(folder):
            self.detail = ("pyLoad: could not read its Download Folder "
                           f"({reason or 'not an absolute path'}); set the "
                           "Download Directory to that folder as pyLoad sees it")
            return ""
        self._storage_folder = folder
        return folder

    def _content_path(self, package: dict, storage: str) -> str:
        """Where a finished package's files are, or "" if that is unclear.

        `folder` is empty when "Create folder for each package" was off when
        the package was added [CFG] [DATA]; then only a one-file package
        still points at something that is certainly its own.
        """
        folder = str(package.get("folder") or "").strip()
        if folder:
            return folder if _absolute(folder) else _join_remote(storage, folder)
        finished = [str(link.get("name") or "") for link in self._links(package)
                    if _status(link.get("status")) == FINISHED]
        if len(finished) == 1 and finished[0] not in ("", ".", "..") \
                and not any(sep in finished[0] for sep in "/\\\x00"):
            return _join_remote(storage, finished[0])
        log.warning("pyLoad package %r has no folder of its own; turn on "
                    "'Create folder for each package'", _clean(package.get("name")))
        return ""

    # -- the client interface ---------------------------------------------------

    def reachable(self) -> bool:
        """Ask for pyLoad's version, and say what to fix if that fails."""
        if not self._base:
            self.detail = "pyLoad: no address is set"
            return False
        if not self.configured:
            self.detail = "pyLoad: enter an API key, or a username and password"
            return False
        ok, version, reason = self._api("get_server_version")
        if not ok:
            self.detail = f"pyLoad: {reason}"
            return False
        self.detail = f"pyLoad {_clean(version)}"
        return True

    def add(self, url: str, *, save_path: str | None = None, name: str = "") -> bool:
        """Queue one link as a package of its own.

        The package is named `<title> [romarr-<token>]`. add_package returns
        pyLoad's package id [API], which becomes the job id; the token is how
        ROMarr's packages are told apart from the user's own. `save_path`
        cannot be honoured: add_package takes no folder [API], and pyLoad
        files every package under its own Download Folder.
        """
        self.last_job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "pyLoad is not configured"
            return False
        if urlsplit(str(url or "")).scheme.lower() not in ("http", "https"):
            self.last_error = "pyLoad is only handed http(s) links"
            return False
        stem = _safe_stem(name)[:120].rstrip(" .") or "download"
        package = f"{stem} [romarr-{secrets.token_hex(4)}]"
        # dest is left to its default, the queue [API]: the collector would
        # hold the package until someone moved it by hand.
        ok, pid, reason = self._api(
            "add_package", post=True, args={"name": package, "links": [url]})
        if ok and (isinstance(pid, bool) or not isinstance(pid, int)):
            ok, reason = False, "answered without a package id"
        if not ok:
            self.last_error = f"pyLoad refused the link: {reason}"
            log.warning("%s", self.last_error)
            return False
        self.last_job_id = f"pyload:{pid}"
        self._forget_snapshot()
        return True

    def completed(self, timeout: float | None = None, *, fetch: bool = True) -> list[dict]:
        """Finished ROMarr packages, each with the folder its files are in.

        `fetch` is accepted for the liveness check's sake and means nothing
        here: pyLoad does the downloading, never this method.
        """
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        ok, packages, _ = self._snapshot(deadline)
        if not ok:
            return []
        finished = [p for p in packages if self._classify(p) == "complete"]
        if not finished:
            return []
        storage = self._storage(deadline)
        if not storage:
            # Finished but unplaceable is not the same as gone: flagged as
            # unknown, the stall check leaves these rows alone until the
            # folder is fixed rather than retiring a finished download.
            self._last_api_error = True
            return []
        out = []
        for package in finished:
            content = self._content_path(package, storage)
            if not _remote_path_ok(content):
                self._last_api_error = True
                self.detail = (f"pyLoad: cannot tell where "
                               f"{_clean(package.get('name'))!r} was saved")
                continue
            out.append({
                "id": f"pyload:{_int(package.get('pid'))}",
                "name": str(package.get("name") or ""),
                "content_path": content,
                "save_path": storage,
                "state": "complete",
                "size": _int(package.get("sizetotal")) or _int(package.get("sizedone")),
            })
        return out

    def _unfinished(self, deadline: float | None = None, *,
                    strict: bool = False) -> list[dict]:
        """Rows for ROMarr's running and waiting packages.

        With `strict`, a queue that could not be read raises instead of
        coming back empty: the stall check reads an exception as "unknown",
        while an empty list would tell it every package is gone.
        """
        if not self.configured:
            return []
        ok, packages, speeds = self._snapshot(deadline)
        if not ok:
            if strict:
                raise RuntimeError(self.detail or "pyLoad could not be read")
            return []
        rows = []
        for package in packages:
            kind = self._classify(package)
            if kind not in ("running", "waiting"):
                continue
            pid = _int(package.get("pid"))
            total, done = _int(package.get("sizetotal")), _int(package.get("sizedone"))
            speed, eta = speeds.get(pid, (0, 0))
            # A waiting link is waiting its turn, a host's wait time or a
            # retry [ENUMS]: never dead, and pyLoad says so itself when one
            # is (OFFLINE, FAILED, ABORTED), which failed_jobs reports.
            state = "downloading" if kind == "running" else "queuedDL"
            rows.append({
                "id": f"pyload:{pid}",
                "name": str(package.get("name") or ""),
                "state": state,
                "worker_active": kind == "running",
                "progress": (min(done / total, 1.0) if total else 0.0),
                "dlspeed": speed,
                "eta": eta,
                "size": total,
                "downloaded": done,
            })
        return rows

    def active_downloads(self) -> list[dict]:
        """ROMarr's unfinished packages, shaped for app.py's stall check.

        Raises when pyLoad cannot be read, so a restart is "unknown".
        """
        return self._unfinished(strict=True)

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Per-job progress for the queue page, inside `deadline`."""
        if deadline is None:
            deadline = time.monotonic() + 2
        return {row["id"]: {"progress": round(row["progress"] * 100, 1),
                            "eta": row["eta"], "speed": row["dlspeed"],
                            "dl_state": row["state"]}
                for row in self._unfinished(deadline)}

    def monitor_jobs(self, *, deadline: float | None = None) -> list[dict]:
        """Rich per-package progress for the dashboard monitor, inside `deadline`."""
        if deadline is None:
            deadline = time.monotonic() + 2
        return self._unfinished(deadline, strict=True)

    def failed_jobs(self) -> list[dict]:
        """ROMarr packages pyLoad gave up on.

        Only an OFFLINE link is the release's fault -- the file is gone from
        its host. FAILED and ABORTED [ENUMS] cover a host plugin out of date,
        a quota or a user's click, so those are reported without blaming the
        release, and the stall timeout decides.
        """
        if not self.configured:
            return []
        ok, packages, _ = self._snapshot()
        if not ok:
            return []
        out = []
        for package in packages:
            if self._classify(package) != "failed":
                continue
            dead = [link for link in self._links(package)
                    if _status(link.get("status")) in _DEAD]
            reason = next((_clean(link.get("error") or link.get("statusmsg"))
                           for link in dead if link.get("error") or link.get("statusmsg")),
                          "")
            out.append({
                "id": f"pyload:{_int(package.get('pid'))}",
                "name": str(package.get("name") or ""),
                "detail": reason or ("pyLoad skipped every file" if not dead
                                     else "pyLoad could not download it"),
                "release_fault": bool(dead) and all(
                    _status(link.get("status")) == OFFLINE for link in dead),
            })
        return out

    def remove_download(self, download_id: str, *, delete_files: bool = False) -> bool:
        """Delete a ROMarr package from pyLoad's queue.

        Only a package that still carries ROMarr's marker is deleted, so a
        stale id can never take one of the user's own packages with it.
        Whether pyLoad also deletes files is pyLoad's business: the API
        documents only that the package goes [API].
        """
        raw = str(download_id or "").strip()
        number = raw[len("pyload:"):] if raw.startswith("pyload:") else ""
        if not self.configured or not number.isdigit():
            return False
        ok, packages, _ = self._snapshot(fresh=True)
        if not ok or not any(_int(p.get("pid")) == int(number) for p in packages):
            return False
        done, _, reason = self._api(
            "delete_packages", post=True, args={"package_ids": [int(number)]})
        if not done:
            log.warning("pyLoad could not delete %s: %s", raw, reason)
            return False
        self._forget_snapshot()
        if delete_files:
            log.info("pyLoad deleted package %s; any files it left stay on disk", raw)
        return True


CLIENT_TYPES = {
    KIND: {
        "label": "pyLoad-ng",
        "protocol": "direct",
        "default_port": DEFAULT_PORT,
        "fields": _COMMON + [
            FIELD("api_key", "API Key", "secret", clearable=True,
                  help="Newer pyLoad builds: an API key from pyLoad's web "
                       "interface (it starts with pl_). Used instead of the "
                       "username and password when set; empty the field to "
                       "remove a saved key."),
            FIELD("username", "Username",
                  help="Older pyLoad 0.5 builds, which sign in to the API "
                       "with a username and password. Default: pyload"),
            FIELD("password", "Password", "secret"),
            FIELD("save_path", "Download Directory",
                  help="pyLoad's Download Folder as pyLoad sees it "
                       "(/downloads in the linuxserver image). Blank: ROMarr "
                       "reads it from pyLoad, which needs a pyLoad user "
                       "allowed to read settings."),
            FIELD("hoster_links", "Take file-host links", "bool", True,
                  help="Let ROMarr hand pyLoad a file host's page link (not "
                       "only a ready file URL) for its host plugins and "
                       "premium accounts to resolve."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> PyLoad:
    """A pyLoad client from a stored configuration row."""
    client = PyLoad(PyLoadConfig(
        base_url=base_url_for(cfg),
        api_key=str(cfg.get("api_key") or "").strip(),
        username=str(cfg.get("username") or "").strip(),
        password=str(cfg.get("password") or ""),
        save_path=str(cfg.get("save_path") or "").strip(),
        hoster_links=_flag(cfg.get("hoster_links"), True),
    ))
    return _stamp(client, cfg, CLIENT_TYPES[KIND]["label"])
