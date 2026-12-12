"""Tribler, the anonymising BitTorrent client, over its REST API.

Sources, cited again where each is used:

  [INTRO]   https://tribler.readthedocs.io/en/stable/restapi/introduction.html
            -- every request carries the `X-Api-Key` header; the port is set
            with the CORE_API_PORT environment variable.
  [AUTH]    https://tribler.readthedocs.io/en/latest/autoapi/tribler/core/restapi/rest_manager/index.html
            -- ApiKeyMiddleware takes the key from the `X-Api-Key` header, the
            `apikey` query parameter or the `api_key` cookie.
  [DOWNLOADS] https://tribler.readthedocs.io/en/latest/restapi/downloads.html
            -- GET /downloads (fields infohash, name, status, status_code,
            progress 0..1, destination, speed_down in bytes/s, eta in
            seconds, error, num_seeds, size), PUT /downloads (uri, destination,
            anon_hops, safe_seeding -> infohash, started), DELETE
            /downloads/{infohash} (remove_data -> removed).
  [ENDPOINT] https://tribler.readthedocs.io/en/latest/autoapi/tribler/core/libtorrent/restapi/downloads_endpoint/index.html
            -- the endpoint is mounted at `/api/downloads`.
  [TESTS]   https://tribler.readthedocs.io/en/latest/autoapi/tribler/test_unit/core/libtorrent/restapi/test_downloads_endpoint/index.html
            -- "a graceful error is returned when safe seeding is not enabled
            in anonymous mode", and when "no remove data is supplied when
            deleting a download".
  [STATUS]  https://tribler.readthedocs.io/en/latest/autoapi/tribler/core/libtorrent/download_manager/download_state/index.html
            -- DownloadStatus: ALLOCATING_DISKSPACE 0, WAITING_FOR_HASHCHECK 1,
            HASHCHECKING 2, DOWNLOADING 3, SEEDING 4, STOPPED 5,
            STOPPED_ON_ERROR 6, METADATA 7, LOADING 8, EXIT_NODES 9, MOVING
            10, QUEUED 11.
  [DOCKER]  https://tribler.readthedocs.io/en/latest/basics/docker.html
            -- CORE_API_PORT=8085 and CORE_API_KEY in the example; the REST API
            listens on localhost inside the container unless --net=host.
  [CONFIG]  https://tribler.readthedocs.io/en/latest/autoapi/tribler/tribler_config/index.html
            -- download_defaults carries number_hops, safeseeding_enabled and
            completed_dir (finished downloads can be moved elsewhere).
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from dataclasses import dataclass

import requests

from .downloaders import (
    FIELD, _COMMON, _PATH_MAPPING_FIELDS, _bounded_timeout, _retry_after,
    base_url_for,
)

log = logging.getLogger(__name__)

_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LINK = re.compile(r"(?:magnet:\?|https?://)\S+", re.I)

#: [STATUS] by number, read only when an answer carries no status name.
#: Codes above 7 are left out on purpose: that end of the list has changed
#: between Tribler versions (circuits, loading, moving), and a misread code
#: could call a download finished while it is still being moved.
_STATUS_BY_CODE = {0: "ALLOCATING_DISKSPACE", 1: "WAITING_FOR_HASHCHECK",
                   2: "HASHCHECKING", 3: "DOWNLOADING", 4: "SEEDING",
                   5: "STOPPED", 6: "STOPPED_ON_ERROR", 7: "METADATA"}

#: States in which every byte that `progress` counts is where `destination`
#: says. MOVING is the one that looks finished and is not: Tribler can move
#: a completed download to another folder ([CONFIG] completed_dir), and until
#: the move ends the files are in neither place for certain.
_SETTLED = {"SEEDING", "STOPPED", "QUEUED"}

#: Tribler's states in qBittorrent's words, which is what the stall check in
#: app.py reads. Building circuits is not a queue the operator chose, so it
#: maps to stalledDL -- alive only while bytes actually arrive -- rather than
#: to a waiting state that would never be retired.
_QBIT_STATE = {
    "ALLOCATING_DISKSPACE": "allocating",
    "WAITING_FOR_HASHCHECK": "checkingDL",
    "HASHCHECKING": "checkingDL",
    "LOADING": "checkingDL",
    "DOWNLOADING": "downloading",
    "SEEDING": "uploading",
    "STOPPED_ON_ERROR": "error",
    "METADATA": "metaDL",
    "EXIT_NODES": "stalledDL",
    "CIRCUITS": "stalledDL",
    "MOVING": "moving",
}


@dataclass(frozen=True)
class TriblerConfig:
    base_url: str
    api_key: str = ""
    save_path: str = ""
    #: None leaves the number of hops to Tribler's own default
    #: (download_defaults.number_hops, [CONFIG]).
    anon_hops: int | None = None
    category: str = ""       # Tribler has no labels; carried for the status row
    timeout: int = 30


def _hops(value) -> int | None:
    """The form's hop choice as a number, or None for "Tribler decides"."""
    try:
        hops = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return hops if 0 <= hops <= 3 else None


def _number(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _status_name(row: dict) -> str:
    """The status word, from the name Tribler sends or its number.

    Tribler 7 spelled these `DLSTATUS_SEEDING`; the current API sends the
    DownloadStatus name [STATUS]. Both are reduced to the bare name.
    """
    name = str(row.get("status") or "").strip().upper()
    if name.startswith("DLSTATUS_"):
        name = name[len("DLSTATUS_"):]
    if name:
        return name
    code = row.get("status_code")
    return _STATUS_BY_CODE.get(code, "") if isinstance(code, int) else ""


def _join_remote(directory: str, leaf: str) -> str:
    """Join a folder on the Tribler host to a name, in that host's separator."""
    raw = str(directory or "")
    separator = "\\" if ("\\" in raw and "/" not in raw) else "/"
    base = raw.rstrip("/\\")
    if not base:
        return (raw[:1] + leaf) if raw else leaf
    return base + separator + leaf


def _remote_dir_ok(directory) -> bool:
    """An absolute folder with no `..` and no NUL, Windows or POSIX."""
    if not isinstance(directory, str) or not directory or "\x00" in directory:
        return False
    if ".." in directory.replace("\\", "/").split("/"):
        return False
    return directory.startswith(("/", "\\")) or bool(
        re.match(r"^[A-Za-z]:[\\/]", directory))


class Tribler:
    """Tribler's REST API, and the two refusals it hands out unexplained.

    **Anonymous means safe seeding, or no download.** Ask for one or more
    hops without `safe_seeding` and the add is refused [TESTS:
    test_add_download_unsafe_anon_error]. So when the hops field is set above
    zero the add says safe_seeding=true as well; when it is left on "Tribler's
    default" neither is sent, and Tribler applies its own settings.

    **A delete needs `remove_data`, even to keep the data.** Leave it out and
    the delete is refused [TESTS: test_delete_download_no_remove_data], so
    `remove_download` always says false out loud.

    Tribler has no labels, so `completed` reports every finished download it
    holds, as aria2's does; the importer claims only the infohashes and
    titles it is waiting for. Its paths are those of the machine Tribler runs
    on -- the Remote Path / Local Path fields translate them.
    """

    protocol = "torrent"
    name = "Tribler"

    BUSY_FALLBACK = 30.0

    def __init__(self, config: TriblerConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._added = threading.local()
        self._not_before = 0.0
        self.detail = ""
        #: Why the last add failed; the grab path shows it on the queue row.
        self.last_error = ""
        #: Set when `completed` could not ask Tribler at all, so the stalled-
        #: download sweep reads "could not tell" rather than "not there".
        self._last_api_error = False

    #: The infohash of the download the last `add` on this thread created.
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.api_key)

    def _url(self, path: str) -> str:
        # [ENDPOINT]: the REST API lives under /api.
        return f"{self._config.base_url.rstrip('/')}/api{path}"

    def _request(self, method: str, path: str, *, payload: dict | None = None,
                 _deadline: float | None = None):
        """One API call: decoded JSON, or None with `detail` saying why."""
        if time.monotonic() < self._not_before:
            self.detail = "Tribler asked ROMarr to wait; not calling it again yet"
            return None
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return None
        # [INTRO]: the key travels in X-Api-Key. Never in the query string,
        # which [AUTH] would also accept: a query string ends up in logs.
        kwargs: dict = {"timeout": req_timeout,
                        "headers": {"X-Api-Key": self._config.api_key}}
        if payload is not None:
            kwargs["json"] = payload
        try:
            response = getattr(self._session, method)(self._url(path), **kwargs)
        except requests.RequestException as err:
            self.detail = f"could not reach Tribler ({err.__class__.__name__})"
            log.warning("tribler %s %s failed: %s", method.upper(), path,
                        err.__class__.__name__)
            return None
        status = int(getattr(response, "status_code", 200) or 200)
        if status in (429, 503):
            headers = getattr(response, "headers", None) or {}
            wait = _retry_after(headers.get("Retry-After", ""),
                                self.BUSY_FALLBACK)
            self._not_before = time.monotonic() + wait
            self.detail = (f"Tribler is busy (HTTP {status}); "
                           f"trying again in {int(wait)}s")
            return None
        if status in (401, 403):
            self.detail = (f"Tribler refused the API key (HTTP {status}) -- "
                           "check CORE_API_KEY or the key in Tribler's "
                           "configuration")
            return None
        if status >= 400:
            self.detail = f"Tribler answered HTTP {status}{self._reason(response)}"
            log.warning("tribler %s %s: HTTP %s", method.upper(), path, status)
            return None
        try:
            return response.json()
        except ValueError:
            self.detail = ("Tribler's address answered with something that is "
                           "not JSON -- the web UI's page, or a proxy's?")
            log.warning("tribler %s %s: the answer was not JSON",
                        method.upper(), path)
            return None

    @classmethod
    def _reason(cls, response) -> str:
        """Tribler's error message from a failed answer, if it sent one."""
        try:
            body = response.json()
        except (ValueError, AttributeError):
            return ""
        return cls._reason_from(body) if isinstance(body, dict) else ""

    # -- health -----------------------------------------------------------

    def reachable(self) -> bool:
        if not self.configured:
            self.detail = "no URL or API key set"
            return False
        body = self._request("get", "/downloads")
        if not isinstance(body, dict) or not isinstance(body.get("downloads"), list):
            if isinstance(body, (dict, list)):
                self.detail = "that address answered, but not the way Tribler does"
            return False
        self.detail = f"Tribler, {len(body['downloads'])} download(s)"
        checkpoints = body.get("checkpoints")
        if isinstance(checkpoints, dict) and checkpoints.get("all_loaded") is False:
            loaded = int(_number(checkpoints.get("loaded")))
            total = int(_number(checkpoints.get("total")))
            self.detail += f", still loading ({loaded} of {total})"
        return True

    # -- adding -----------------------------------------------------------

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        """PUT /api/downloads with the link [DOWNLOADS]."""
        self._added.job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "Tribler needs a URL and an API key"
            return False
        link = str(magnet_or_url or "").strip()
        if not link:
            return False
        payload: dict = {"uri": link}
        destination = save_path or self._config.save_path
        if destination:
            payload["destination"] = destination
        hops = self._config.anon_hops
        if hops is not None:
            payload["anon_hops"] = hops
            if hops > 0:
                # [TESTS]: anonymous without safe seeding is refused.
                payload["safe_seeding"] = True
        body = self._request("put", "/downloads", payload=payload)
        if not isinstance(body, dict) or body.get("error"):
            if isinstance(body, dict):
                self.detail = f"Tribler refused the download{self._reason_from(body)}"
            self.last_error = self.detail or "Tribler did not accept the download"
            log.warning("tribler refused the download: %s", self.detail)
            return False
        identity = str(body.get("infohash") or "").strip().lower()
        if _HASH.fullmatch(identity):
            self._added.job_id = identity
        return True

    @staticmethod
    def _reason_from(body: dict) -> str:
        """The error text, as a string or as {"message": ...}, links cut out."""
        error = body.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        text = _LINK.sub("<link>", str(error or "")).strip()
        return f": {text[:200]}" if text else ""

    # -- reading ----------------------------------------------------------

    def _rows(self, *, _deadline: float | None = None) -> list[dict]:
        """Every download Tribler lists, normalised; [] when it cannot say."""
        body = self._request("get", "/downloads", _deadline=_deadline)
        listing = body.get("downloads") if isinstance(body, dict) else None
        if not isinstance(listing, list):
            self._last_api_error = True
            return []
        checkpoints = body.get("checkpoints")
        if isinstance(checkpoints, dict) and checkpoints.get("all_loaded") is False:
            # Tribler answers while it is still loading its downloads from
            # disk, with a list that may be missing some [DOWNLOADS:
            # checkpoints; TESTS: unloaded checkpoints]. A download absent
            # from that list has not gone anywhere.
            self._last_api_error = True
        rows = []
        for item in listing[:10000]:
            if not isinstance(item, dict):
                continue
            identity = str(item.get("infohash") or "").strip().lower()
            if not _HASH.fullmatch(identity):
                continue
            status = _status_name(item)
            fraction = max(0.0, min(1.0, _number(item.get("progress"))))
            eta = _number(item.get("eta"), -1.0)
            rows.append({
                "hash": identity,
                "name": str(item.get("name") or ""),
                "folder": item.get("destination"),
                "status": status,
                "fraction": fraction,
                "speed": max(0, int(_number(item.get("speed_down")))),
                "eta": int(eta) if 0 <= eta < 8640000 else None,
                "seeds": max(0, int(_number(item.get("num_seeds")))),
                "error": str(item.get("error") or ""),
            })
        return rows

    @staticmethod
    def _finished(row: dict) -> bool:
        """Every byte down and the files left where `destination` says."""
        return (row["fraction"] >= 1.0 and row["status"] in _SETTLED
                and not row["error"])

    @staticmethod
    def _qbit_state(row: dict) -> str:
        status, done = row["status"], row["fraction"] >= 1.0
        if status == "STOPPED":
            return "pausedUP" if done else "pausedDL"
        if status == "QUEUED":
            return "queuedUP" if done else "queuedDL"
        return _QBIT_STATE.get(status, "unknown")

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Tribler downloads, bounded by `timeout`.

        The payload is `destination` joined with the download's name: the
        folder a multi-file torrent creates, or the single file itself.
        """
        self._last_api_error = False
        if not self.configured:
            return []
        deadline = (None if timeout is None
                    else time.monotonic() + max(0.0, float(timeout)))
        out = []
        for row in self._rows(_deadline=deadline):
            if not self._finished(row):
                continue
            folder, name = row["folder"], row["name"]
            if (not _remote_dir_ok(folder) or not name or name in (".", "..")
                    or "/" in name or "\\" in name):
                continue
            out.append({"id": row["hash"], "hash": row["hash"], "name": name,
                        "save_path": folder,
                        "content_path": _join_remote(folder, name),
                        "state": "complete"})
        return out

    def active_downloads(self) -> list[dict]:
        """Every download, shaped for the stall check."""
        if not self.configured:
            return []
        return [{"hash": row["hash"], "id": row["hash"], "name": row["name"],
                 "progress": row["fraction"], "dlspeed": row["speed"],
                 "num_seeds": row["seeds"], "state": self._qbit_state(row)}
                for row in self._rows()]

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Per-infohash progress for the queue page, inside `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        return {row["hash"]: {"progress": round(row["fraction"] * 100, 1),
                              "eta": row["eta"], "speed": row["speed"],
                              "dl_state": self._qbit_state(row)}
                for row in self._rows(_deadline=deadline)}

    def remove_download(self, download_id: str, *,
                        delete_files: bool = False) -> bool:
        """DELETE /api/downloads/{infohash}, data kept unless asked [DOWNLOADS]."""
        identity = str(download_id or "").strip().lower()
        if not self.configured or not _HASH.fullmatch(identity):
            return False
        body = self._request("delete", f"/downloads/{identity}",
                             payload={"remove_data": bool(delete_files)})
        return isinstance(body, dict) and body.get("removed") is True


def _stamp(client, cfg: dict, label: str):
    """The identity build_client gives every client it makes."""
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or label
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client


CLIENT_TYPES = {
    "tribler": {
        "label": "Tribler",
        "protocol": "torrent",
        # [DOCKER]: the documented example runs the API on CORE_API_PORT=8085.
        "default_port": 8085,
        "fields": _COMMON + [
            FIELD("api_key", "API Key", "secret",
                  help="Tribler's REST API key: the CORE_API_KEY you started "
                       "it with, the key= part of its web UI's address, or "
                       "the key in its configuration file."),
            FIELD("save_path", "Destination",
                  help="A folder as Tribler sees it. Blank uses Tribler's own "
                       "download folder."),
            FIELD("anon_hops", "Anonymity Hops", "select", "",
                  options=[("", "Tribler's default"),
                           ("0", "0 - plain BitTorrent, not anonymous"),
                           ("1", "1 hop"), ("2", "2 hops"), ("3", "3 hops")],
                  help="How many relays Tribler routes each download through. "
                       "More hops hide you better and download more slowly. "
                       "Any hops at all also turn on Tribler's safe seeding, "
                       "which it requires for an anonymous download."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> Tribler:
    """A Tribler client from a stored configuration row."""
    client = Tribler(TriblerConfig(
        base_url=base_url_for(cfg),
        api_key=str(cfg.get("api_key") or ""),
        save_path=str(cfg.get("save_path") or ""),
        anon_hops=_hops(cfg.get("anon_hops")),
        category=str(cfg.get("category") or "")))
    return _stamp(client, cfg, CLIENT_TYPES["tribler"]["label"])
