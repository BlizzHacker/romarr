"""JDownloader 2, driven over its local "Deprecated API".

JDownloader offers two ways in. MyJDownloader goes through AppWork's
connection server with a cloud account, a login secret and HMAC-signed,
encrypted calls; the "Deprecated API" is the same command set served
straight from JDownloader on a local port, with no account and no crypto.
ROMarr uses the second: it works on a server with no cloud account, it needs
nothing beyond `requests`, and nothing about the user's downloads leaves the
network. Every route, parameter and field below is taken from these sources;
the bracketed tags are cited again where each one is used:

  [DEV]     https://my.jdownloader.org/developers/ -- the official API
            reference. "It's possible to access the JDownloader API directly
            (Bypass our server) ... by enabling the so called 'Deprecated
            API' in the Advanced Options." "The API is REST based, but
            currently only GET and POST routes are offered." "The parameter
            in GET/POST requests are important. Use the documented order or
            you won't get a positive response." "The API expects JSON Input
            and will return JSON output." URL encoding is required for every
            URL parameter. "All HTTP Response codes except 200 are errors or
            exceptions"; an error body carries `src`, `type` and an optional
            `data`. Routes used here:
              /jd/version                              -> long
              /linkgrabberv2/addLinks?query            AddLinksQuery
                                                       -> LinkCollectingJob {id}
              /linkgrabberv2/queryPackages?queryParams CrawledPackageQuery
                                                       -> [CrawledPackage]
              /linkgrabberv2/removeLinks?linkIds&packageIds
              /downloadsV2/queryPackages?queryParams   PackageQuery
                                                       -> [FilePackage]
              /downloadsV2/removeLinks?linkIds&packageIds
  [JLESAGE] https://github.com/jlesage/docker-jdownloader-2/issues/68 -- the
            Deprecated API listens on port 3128; the advanced setting
            `RemoteAPI.deprecatedapilocalhostonly` keeps it on localhost until
            it is unticked; `GET /jd/getCoreRevision` answers
            `{"data" : 43190}`, so an answer arrives wrapped in "data".
  [NAV]     https://github.com/navjot9393/nav-downloader -- the same three
            switches as cfg/org.jdownloader.api.RemoteAPIConfig.json stores
            them ("deprecatedapienabled", "deprecatedapilocalhostonly",
            "deprecatedapiport": 3128); "JDownloader's local API has no
            password, so never publish port 3128"; JDownloader rewrites that
            file when it exits, so it is edited while JDownloader is stopped.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import requests

from .downloaders import (
    FIELD, _COMMON, _PATH_MAPPING_FIELDS, _bounded_timeout, _retry_after,
    _safe_stem, base_url_for,
)
from .downloaders import _checkbox as _flag
from .downloaders import _count as _int
from .downloaders import _remote_join as _join_remote
from .downloaders import _remote_path_ok
from .downloaders import _service_text as _clean
from .downloaders import _stamp_client as _stamp

log = logging.getLogger(__name__)

KIND = "jdownloader"

#: [JLESAGE], [NAV]: the Deprecated API's default port.
DEFAULT_PORT = 3128

#: The job marker in a package's folder name. JDownloader has no label or
#: category that its API can set at add time and read back, and the id
#: addLinks returns is a link-crawler job [DEV], not the package the links end
#: up in. So ROMarr names the folder it asks for after the job, and finds the
#: package again by its `saveTo`, which every package reports [DEV].
_TOKEN = re.compile(r"\[romarr-([0-9a-f]{8})\]")


#: The FilePackage fields asked for [DEV]. JDownloader returns only the
#: fields a query switches on, so a field left out here is simply absent.
_PACKAGE_QUERY = {
    "bytesLoaded": True, "bytesTotal": True, "childCount": True,
    "enabled": True, "eta": True, "finished": True, "running": True,
    "saveTo": True, "speed": True,
}

#: The CrawledPackage fields asked for [DEV]. The query flags are named
#: `available...Count`; the answer calls the same numbers `...Count`.
_CRAWLED_QUERY = {
    "availableOfflineCount": True, "availableOnlineCount": True,
    "availableTempUnknownCount": True, "availableUnknownCount": True,
    "bytesTotal": True, "childCount": True, "enabled": True, "saveTo": True,
}


@dataclass(frozen=True)
class JDownloaderConfig:
    base_url: str
    save_path: str = ""          # the download root as JDownloader sees it
    hoster_links: bool = True    # offer file-host links, not only files
    timeout: int = 30


def _parent_remote(path: str) -> str:
    """The folder above `path`, whichever separator the remote host uses."""
    raw = str(path or "").rstrip("/\\")
    cut = max(raw.rfind("/"), raw.rfind("\\"))
    if cut <= 0:
        return raw[:1] if cut == 0 else ""
    parent = raw[:cut]
    # "C:" alone means "the current folder on C:", not the drive's root.
    return parent + raw[cut] if re.fullmatch(r"[A-Za-z]:", parent) else parent


class JDownloader:
    """A JDownloader 2 instance reached through its local Deprecated API.

    It takes direct links and file-host links alike: JDownloader's own host
    plugins (and any premium accounts the user gave it) fetch the file, which
    is the reason to use it for hosts ROMarr cannot fetch itself.

    Calls are GETs with one JSON value per parameter, URL-encoded, in the
    documented order [DEV]; nothing needs a POST. There is no password: the
    Deprecated API has none [NAV], which is why it is off and bound to
    localhost until the user changes both settings.
    """

    protocol = "direct"
    name = "JDownloader"
    TAKES_NAME = True
    #: Seconds a listing is reused. Liveness, the import sweep and the queue
    #: page all ask within moments of each other, and two lists per refresh
    #: is enough work for a desktop app.
    SNAPSHOT_TTL = 5.0

    def __init__(self, config: JDownloaderConfig, session=None):
        self._config = config
        self._base = str(config.base_url or "").rstrip("/")
        self._session = session or requests.Session()
        self.detail = ""
        self.last_error = ""
        self.last_job_id = ""
        #: True after a listing could not be read. app.py treats that as
        #: "unknown", which keeps a row from being retired as stalled while
        #: JDownloader is merely restarting.
        self._last_api_error = False
        self._cool_until = 0.0
        self._lock = threading.Lock()
        self._cache: tuple[float, list, list] | None = None

    # -- configuration -------------------------------------------------------

    @property
    def configured(self) -> bool:
        """An address and a download root.

        The root is required: the folder ROMarr names inside it is how a
        finished package is told apart from the user's own downloads.
        """
        return bool(self._base and str(self._config.save_path or "").strip())

    @property
    def takes_hoster_links(self) -> bool:
        """Whether the file-host route may hand this client a host's page link.

        Read by hosters.HosterRoute. JDownloader resolves those links with its
        own host plugins; turning this off keeps it to ready-made file URLs.
        """
        return bool(self._config.hoster_links)

    # -- transport -------------------------------------------------------------

    def _call(self, path: str, params: list | tuple = (), *,
              deadline: float | None = None, want_data: bool = True):
        """One API call. Returns (ok, data, reason) and never raises.

        `params` is a list of (name, value) pairs. The names are written out
        for whoever reads a log, but JDownloader matches values by position,
        so the list order is the documented order [DEV]. Each value travels
        as JSON, URL-encoded [DEV]; JSON's own escaping keeps a non-ASCII
        release title intact on its way through the query string.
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
        query = "&".join(
            f"{name}={quote(json.dumps(value, separators=(',', ':')), safe='')}"
            for name, value in params)
        url = f"{self._base}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        try:
            response = self._session.get(url, timeout=timeout)
        except requests.Timeout:
            return False, None, "timed out"
        except (requests.RequestException, ValueError, OSError) as err:
            return False, None, f"could not connect ({type(err).__name__})"
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 429:
            headers = getattr(response, "headers", None) or {}
            self._cool_until = time.monotonic() + _retry_after(
                headers.get("Retry-After", ""), 60.0)
            return False, None, "rate limited (HTTP 429)"
        try:
            body = response.json()
        except ValueError:
            body = None
        if status != 200:
            # [DEV]: every status but 200 is an error, with {src, type, data}.
            if isinstance(body, dict) and body.get("type"):
                return False, None, f"HTTP {status} {_clean(body.get('type'))}"
            return False, None, f"HTTP {status}"
        if isinstance(body, dict) and "data" in body:
            return True, body["data"], ""       # [JLESAGE]: {"data": ...}
        if body is None and want_data:
            return False, None, ("answered with something that is not JSON; "
                                 "is this the Deprecated API port?")
        return True, body, ""

    # -- listing ---------------------------------------------------------------

    def _snapshot(self, deadline: float | None = None, *, fresh: bool = False):
        """(ok, download packages, link-grabber packages), briefly cached."""
        with self._lock:
            cached = self._cache
        if (not fresh and cached is not None
                and time.monotonic() - cached[0] < self.SNAPSHOT_TTL):
            self._last_api_error = False
            return True, cached[1], cached[2]
        ok, packages, reason = self._call(
            "downloadsV2/queryPackages", [("queryParams", _PACKAGE_QUERY)],
            deadline=deadline)
        if ok and not isinstance(packages, list):
            ok, reason = False, "answered with an unexpected package list"
        crawled = []
        if ok:
            # Links wait in the link grabber while JDownloader checks them;
            # with autostart they move on by themselves. Not being able to
            # read this second list is not worth failing the first for.
            got, crawled, _ = self._call(
                "linkgrabberv2/queryPackages",
                [("queryParams", _CRAWLED_QUERY)], deadline=deadline)
            if not got or not isinstance(crawled, list):
                crawled = []
        if not ok:
            self._last_api_error = True
            self.detail = f"JDownloader: {reason}"
            return False, [], []
        packages = [p for p in packages if isinstance(p, dict)]
        crawled = [p for p in crawled if isinstance(p, dict)]
        with self._lock:
            self._cache = (time.monotonic(), packages, crawled)
        self._last_api_error = False
        return True, packages, crawled

    def _forget_snapshot(self) -> None:
        with self._lock:
            self._cache = None

    @staticmethod
    def _token(package: dict) -> str:
        """The ROMarr job token in a package's folder, or ""."""
        found = _TOKEN.search(str(package.get("saveTo") or ""))
        return found.group(1) if found else ""

    @staticmethod
    def _finished(package: dict) -> bool:
        """Finished, and something was actually written.

        `finished` alone is not trusted with an empty package: a package
        whose every link was dropped can end with nothing loaded, and
        importing an empty folder only turns a download failure into a
        harder-to-read import failure.
        """
        return package.get("finished") is True and _int(package.get("bytesLoaded")) > 0

    @staticmethod
    def _state(package: dict) -> str:
        """A FilePackage in the qBittorrent words app.py's stall check reads.

        JDownloader reports why a package is not moving only as translated
        text (FilePackage.status [DEV]), so a package that is not running is
        reported as waiting its turn -- JDownloader runs a few downloads at a
        time and queues the rest -- and is never retired as stalled while it
        sits in JDownloader. One it cannot finish is removed there by the
        user, after which the stall timeout retires the queue row.
        """
        if package.get("running") is True or _int(package.get("speed")) > 0:
            return "downloading"
        if package.get("enabled") is False:
            return "pausedDL"
        return "queuedDL"

    @staticmethod
    def _all_offline(crawled: dict) -> bool:
        """Every link of a link-grabber package was checked and is offline."""
        children = _int(crawled.get("childCount"))
        return children > 0 and _int(crawled.get("offlineCount")) >= children

    # -- the client interface ---------------------------------------------------

    def reachable(self) -> bool:
        """Ask for JDownloader's version, and say what to fix if that fails."""
        if not self._base:
            self.detail = "JDownloader: no address is set"
            return False
        ok, version, reason = self._call("jd/version")
        if not ok:
            self.detail = (
                f"JDownloader: {reason}. In JDownloader, Settings > Advanced "
                "Settings, search for deprecatedapi: enable the Deprecated "
                "API, untick deprecatedapilocalhostonly if ROMarr runs on "
                "another machine or container, check the port (3128 by "
                "default), then restart JDownloader.")
            return False
        if not str(self._config.save_path or "").strip():
            self.detail = ("JDownloader answers, but the Download Directory is "
                           "empty; set it to a folder as JDownloader sees it")
            return False
        self.detail = f"JDownloader {version}"
        return True

    def add(self, url: str, *, save_path: str | None = None, name: str = "") -> bool:
        """Hand one link to JDownloader as a package of its own.

        The package goes to `<root>/<title> [romarr-<token>]`, which is both
        where ROMarr will import from and how it recognises the package
        later. overwritePackagizerRules keeps the user's packagizer from
        moving or renaming it; autoExtract is off because ROMarr unpacks
        archives itself, and a finished package must mean finished files,
        not "extraction pending"; deepDecrypt is off because the link is the
        file or the host's file page, not a page to crawl for more links
        [DEV] AddLinksQuery.
        """
        self.last_job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "JDownloader is not configured"
            return False
        if urlsplit(str(url or "")).scheme.lower() not in ("http", "https"):
            self.last_error = "JDownloader is only handed http(s) links"
            return False
        token = secrets.token_hex(4)
        stem = _safe_stem(name)[:120].rstrip(" .") or "download"
        root = str(save_path or self._config.save_path).strip()
        # The token goes in the package name too: the link grabber files
        # links under their package name, and two grabs of one title must
        # not end up as one package with one folder.
        folder = f"{stem} [romarr-{token}]"
        query = {
            "links": url,
            "packageName": folder,
            "destinationFolder": _join_remote(root, folder),
            "autostart": True,
            "autoExtract": False,
            "deepDecrypt": False,
            "overwritePackagizerRules": True,
            "assignJobID": True,
        }
        ok, _job, reason = self._call("linkgrabberv2/addLinks", [("query", query)])
        if not ok:
            self.last_error = f"JDownloader refused the link: {reason}"
            log.warning("%s", self.last_error)
            return False
        self.last_job_id = f"jdownloader:{token}"
        self._forget_snapshot()
        return True

    def completed(self, timeout: float | None = None, *, fetch: bool = True) -> list[dict]:
        """Finished packages ROMarr added, with the folder each one is in.

        `fetch` is accepted for the liveness check's sake and means nothing
        here: JDownloader does the downloading, never this method.
        """
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        ok, packages, _crawled = self._snapshot(deadline)
        if not ok:
            return []
        out = []
        for package in packages:
            token = self._token(package)
            folder = str(package.get("saveTo") or "")
            if not token or not self._finished(package):
                continue
            if not _remote_path_ok(folder):
                # Finished but unplaceable is not the same as gone: flagged
                # as unknown, the stall check leaves the row alone.
                self._last_api_error = True
                self.detail = f"JDownloader: {_clean(folder)!r} is not an absolute folder"
                continue
            out.append({
                "id": f"jdownloader:{token}",
                "name": str(package.get("name") or ""),
                "content_path": folder,
                "save_path": _parent_remote(folder),
                "state": "complete",
                "size": _int(package.get("bytesTotal")),
            })
        return out

    def _ours_unfinished(self, deadline: float | None = None, *,
                         strict: bool = False) -> list[dict]:
        """Active rows for every ROMarr package still in either list.

        With `strict`, a listing that could not be read raises instead of
        coming back empty: the stall check reads an exception as "unknown",
        while an empty list would tell it every package is gone.
        """
        if not self.configured:
            return []
        ok, packages, crawled = self._snapshot(deadline)
        if not ok:
            if strict:
                raise RuntimeError(self.detail or "JDownloader could not be read")
            return []
        rows, seen = [], set()
        for package in packages:
            token = self._token(package)
            if not token or self._finished(package):
                continue
            seen.add(token)
            total, done = _int(package.get("bytesTotal")), _int(package.get("bytesLoaded"))
            state = self._state(package)
            rows.append({
                "id": f"jdownloader:{token}",
                "name": str(package.get("name") or ""),
                "state": state,
                "worker_active": state == "downloading",
                "progress": (min(done / total, 1.0) if total else 0.0),
                "dlspeed": _int(package.get("speed")),
                "eta": _int(package.get("eta")),
                "size": total,
                "downloaded": done,
            })
        for package in crawled:
            token = self._token(package)
            if not token or token in seen or self._all_offline(package):
                continue
            seen.add(token)
            # Still being checked, or waiting for the move to the download
            # list: waiting, not dead.
            rows.append({
                "id": f"jdownloader:{token}",
                "name": str(package.get("name") or ""),
                "state": "queuedDL",
                "worker_active": False,
                "progress": 0.0,
                "dlspeed": 0,
                "eta": 0,
                "size": _int(package.get("bytesTotal")),
                "downloaded": 0,
            })
        return rows

    def active_downloads(self) -> list[dict]:
        """ROMarr's unfinished packages, shaped for app.py's stall check.

        Raises when JDownloader cannot be read, so a restart is "unknown".
        """
        return self._ours_unfinished(strict=True)

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Per-job progress for the queue page, inside `deadline`."""
        if deadline is None:
            deadline = time.monotonic() + 2
        return {row["id"]: {"progress": round(row["progress"] * 100, 1),
                            "eta": row["eta"], "speed": row["dlspeed"],
                            "dl_state": row["state"]}
                for row in self._ours_unfinished(deadline)}

    def monitor_jobs(self, *, deadline: float | None = None) -> list[dict]:
        """Rich per-job progress for the dashboard monitor, inside `deadline`."""
        if deadline is None:
            deadline = time.monotonic() + 2
        return self._ours_unfinished(deadline, strict=True)

    def failed_jobs(self) -> list[dict]:
        """Jobs whose every link JDownloader checked and found offline.

        Only the link grabber reports this as numbers (CrawledPackage
        offlineCount [DEV]). A file that is gone from its host is the
        release's fault, so the row is failed and the next release tried.
        A job some of whose links already moved on to the download list is
        left alone: whatever is missing will show at import.
        """
        if not self.configured:
            return []
        ok, packages, crawled = self._snapshot()
        if not ok:
            return []
        moving = {self._token(p) for p in packages} - {""}
        out = []
        for package in crawled:
            token = self._token(package)
            if not token or token in moving or not self._all_offline(package):
                continue
            out.append({
                "id": f"jdownloader:{token}",
                "name": str(package.get("name") or ""),
                "detail": "JDownloader found every link offline",
                "release_fault": True,
            })
        return out

    def remove_download(self, download_id: str, *, delete_files: bool = False) -> bool:
        """Take a ROMarr job out of both of JDownloader's lists.

        removeLinks drops packages from a list and leaves their files on disk
        [DEV]; there is no documented call here that deletes them, so
        `delete_files` cannot be honoured and the folder stays for the user.
        """
        raw = str(download_id or "").strip()
        token = raw[len("jdownloader:"):] if raw.startswith("jdownloader:") else ""
        if not self.configured or not re.fullmatch(r"[0-9a-f]{8}", token):
            return False
        ok, packages, crawled = self._snapshot(fresh=True)
        if not ok:
            return False
        removed = False
        for route, rows in (("downloadsV2/removeLinks", packages),
                            ("linkgrabberv2/removeLinks", crawled)):
            ids = [p["uuid"] for p in rows
                   if self._token(p) == token and isinstance(p.get("uuid"), int)]
            if not ids:
                continue
            done, _, reason = self._call(
                route, [("linkIds", []), ("packageIds", ids)], want_data=False)
            if not done:
                log.warning("JDownloader could not remove %s: %s", raw, reason)
                return False
            removed = True
        if removed:
            self._forget_snapshot()
            if delete_files:
                log.info("JDownloader removed %s; its files stay on disk", raw)
        return removed


CLIENT_TYPES = {
    KIND: {
        "label": "JDownloader 2",
        "protocol": "direct",
        "default_port": DEFAULT_PORT,
        "fields": _COMMON + [
            FIELD("save_path", "Download Directory", default="/output/romarr",
                  help="A folder as JDownloader sees it. Each release gets "
                       "its own subfolder in here, named after it, and "
                       "ROMarr imports from that subfolder."),
            FIELD("hoster_links", "Take file-host links", "bool", True,
                  help="Let ROMarr hand JDownloader a file host's page link "
                       "(not only a ready file URL) for its host plugins and "
                       "premium accounts to resolve."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> JDownloader:
    """A JDownloader client from a stored configuration row."""
    client = JDownloader(JDownloaderConfig(
        base_url=base_url_for(cfg),
        save_path=str(cfg.get("save_path") or "").strip(),
        hoster_links=_flag(cfg.get("hoster_links"), True),
    ))
    return _stamp(client, cfg, CLIENT_TYPES[KIND]["label"])
