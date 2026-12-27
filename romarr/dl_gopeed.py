"""Gopeed, driven over its REST API.

Gopeed is a cross-platform download manager (HTTP and BitTorrent) for
Windows, macOS, Linux, Android, iOS and Docker. Its REST API is turned on in
the app and served on a TCP port of the user's choosing. Every route, field
and value below is taken from these sources; the bracketed tags are cited
again where each one is used:

  [DEV]  https://gopeed.com/docs/dev-api -- the API is enabled under
         Settings -> Advanced -> Communication Protocol by choosing TCP and a
         port; an API token is set under Settings -> Advanced -> API Token;
         "The above settings take effect after a restart."
  [OAS]  https://gopeed.com/openapi.json -- server http://127.0.0.1:9999/;
         the token travels in the `X-Api-Token` header; every answer is
         `{code, msg, data}` where `code` 0 means success and `msg` carries
         the error otherwise. Routes used here:
           GET    /api/v1/info
           GET    /api/v1/tasks              -> [Task]
           POST   /api/v1/tasks              {req: {url, labels}, opts: {path}}
                                             -> data: string
           DELETE /api/v1/tasks/{id}?force=  force: "Also delete files"
         Task: id, name, meta {req {url, labels}, opts {name, path},
         res {name, size, files}}, status (ready | running | pause | wait |
         error | done), progress {used, speed, downloaded, ...}, size.
         Options.path: "Specify the path to save the file".
"""

from __future__ import annotations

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

KIND = "gopeed"

#: [OAS]: the server the specification names.
DEFAULT_PORT = 9999

#: The label ROMarr puts on every task it adds, and the token it carries.
#: [OAS] Request.labels is a string map, so the token travels with the task
#: and comes back in meta.req.labels; a task without it is the user's own.
_LABEL = "romarr"
_TOKEN = re.compile(r"[0-9a-f]{8}")

#: [OAS] TaskStatus.
_RUNNING, _DONE, _ERROR, _PAUSE = "running", "done", "error", "pause"


@dataclass(frozen=True)
class GopeedConfig:
    base_url: str
    api_token: str = ""
    save_path: str = ""          # the download root as Gopeed sees it
    hoster_links: bool = False   # Gopeed has no file-host plugins of its own
    timeout: int = 30


class Gopeed:
    """A Gopeed instance reached through its REST API.

    Each grab is a task of its own, saved to `<root>/<release> [romarr-<token>]`
    and labelled with the token, which is how it is found again.
    """

    protocol = "direct"
    name = "Gopeed"
    TAKES_NAME = True
    #: Seconds a task listing is reused: liveness, the import sweep and the
    #: queue page all ask within moments of each other.
    SNAPSHOT_TTL = 5.0

    def __init__(self, config: GopeedConfig, session=None):
        self._config = config
        self._base = str(config.base_url or "").rstrip("/")
        self._session = session or requests.Session()
        self.detail = ""
        self.last_error = ""
        self.last_job_id = ""
        self._last_api_error = False
        self._cool_until = 0.0
        self._lock = threading.Lock()
        self._cache: tuple[float, list] | None = None

    @property
    def configured(self) -> bool:
        """An address and a download root, which ROMarr's folders go in."""
        return bool(self._base and str(self._config.save_path or "").strip())

    @property
    def takes_hoster_links(self) -> bool:
        """Off by default: Gopeed fetches plain URLs, not a host's page."""
        return bool(self._config.hoster_links)

    # -- transport -------------------------------------------------------------

    def _call(self, method: str, path: str, *, params=None, body=None,
              deadline: float | None = None):
        """One API call: (ok, data, reason). Never raises."""
        if not self._base:
            return False, None, "no address is set"
        now = time.monotonic()
        if now < self._cool_until:
            return False, None, (f"asked to slow down; trying again in "
                                 f"{int(self._cool_until - now) + 1} s")
        timeout = _bounded_timeout(self._config.timeout, deadline)
        if timeout is None:
            return False, None, "ran out of time"
        kwargs: dict = {"timeout": timeout}
        if self._config.api_token:
            kwargs["headers"] = {"X-Api-Token": self._config.api_token}   # [OAS]
        if params:
            kwargs["params"] = params
        if body is not None:
            kwargs["json"] = body
        try:
            response = getattr(self._session, method)(f"{self._base}{path}", **kwargs)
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
        if status in (401, 403):
            return False, None, f"refused the API token (HTTP {status})"
        try:
            envelope = response.json()
        except ValueError:
            envelope = None
        if status != 200:
            return False, None, f"HTTP {status}"
        if not isinstance(envelope, dict) or "code" not in envelope:
            return False, None, ("answered with something that is not Gopeed's "
                                 "API; check the address and port")
        if envelope.get("code") != 0:
            # [OAS]: `msg`; the specification's own example says `message`.
            text = envelope.get("msg") or envelope.get("message") or envelope.get("code")
            return False, None, f"refused: {_clean(text)}"
        return True, envelope.get("data"), ""

    # -- listing ---------------------------------------------------------------

    @staticmethod
    def _token(task: dict) -> str:
        meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        req = meta.get("req") if isinstance(meta.get("req"), dict) else {}
        labels = req.get("labels") if isinstance(req.get("labels"), dict) else {}
        token = str(labels.get(_LABEL) or "")
        return token if _TOKEN.fullmatch(token) else ""

    @staticmethod
    def _folder(task: dict) -> str:
        meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        opts = meta.get("opts") if isinstance(meta.get("opts"), dict) else {}
        return str(opts.get("path") or "")

    def _snapshot(self, deadline: float | None = None, *, fresh: bool = False):
        """(ok, ROMarr's tasks), briefly cached."""
        with self._lock:
            cached = self._cache
        if (not fresh and cached is not None
                and time.monotonic() - cached[0] < self.SNAPSHOT_TTL):
            self._last_api_error = False
            return True, cached[1]
        ok, tasks, reason = self._call("get", "/api/v1/tasks", deadline=deadline)
        if ok and not isinstance(tasks, list):
            ok, reason = False, "answered with an unexpected task list"
        if not ok:
            self._last_api_error = True
            self.detail = f"Gopeed: {reason}"
            return False, []
        ours = [t for t in tasks if isinstance(t, dict) and self._token(t)
                and isinstance(t.get("id"), str) and t.get("id")]
        with self._lock:
            self._cache = (time.monotonic(), ours)
        self._last_api_error = False
        return True, ours

    def _forget_snapshot(self) -> None:
        with self._lock:
            self._cache = None

    @staticmethod
    def _progress(task: dict) -> tuple[int, int, int]:
        """(total, downloaded, speed) in bytes."""
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        return (_int(task.get("size")), _int(progress.get("downloaded")),
                _int(progress.get("speed")))

    # -- the client interface ---------------------------------------------------

    def reachable(self) -> bool:
        if not self._base:
            self.detail = "Gopeed: no address is set"
            return False
        ok, info, reason = self._call("get", "/api/v1/info")
        if not ok:
            self.detail = (f"Gopeed: {reason}. In Gopeed, Settings > Advanced: set "
                           "the Communication Protocol to TCP with a port, set an "
                           "API Token, then restart Gopeed.")
            return False
        if not str(self._config.save_path or "").strip():
            self.detail = ("Gopeed answers, but the Download Directory is empty; "
                           "set it to a folder as Gopeed sees it")
            return False
        version = info.get("version") if isinstance(info, dict) else ""
        self.detail = f"Gopeed {_clean(version)}".strip()
        return True

    def add(self, url: str, *, save_path: str | None = None, name: str = "") -> bool:
        """Create one task in its own folder, labelled with ROMarr's token."""
        self.last_job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "Gopeed is not configured"
            return False
        if urlsplit(str(url or "")).scheme.lower() not in ("http", "https"):
            self.last_error = "Gopeed is only handed http(s) links"
            return False
        token = secrets.token_hex(4)
        stem = _safe_stem(name)[:120].rstrip(" .") or "download"
        root = str(save_path or self._config.save_path).strip()
        body = {
            "req": {"url": url, "labels": {_LABEL: token}},
            "opts": {"path": _join_remote(root, f"{stem} [romarr-{token}]")},
        }
        ok, task_id, reason = self._call("post", "/api/v1/tasks", body=body)
        if ok and (not isinstance(task_id, str) or not task_id.strip()):
            ok, reason = False, "answered without a task id"
        if not ok:
            self.last_error = f"Gopeed refused the link: {reason}"
            log.warning("%s", self.last_error)
            return False
        self.last_job_id = f"gopeed:{task_id.strip()}"
        self._forget_snapshot()
        return True

    def completed(self, timeout: float | None = None, *, fetch: bool = True) -> list[dict]:
        """Finished ROMarr tasks, each with the folder ROMarr gave it."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        ok, tasks = self._snapshot(deadline)
        if not ok:
            return []
        out = []
        for task in tasks:
            if task.get("status") != _DONE:
                continue
            folder = self._folder(task)
            if not _remote_path_ok(folder):
                self._last_api_error = True
                self.detail = f"Gopeed: {_clean(folder)!r} is not an absolute folder"
                continue
            total, done, _ = self._progress(task)
            out.append({
                "id": f"gopeed:{task['id']}",
                "name": str(task.get("name") or ""),
                "content_path": folder,
                "save_path": folder,
                "state": "complete",
                "size": total or done,
            })
        return out

    def _unfinished(self, deadline: float | None = None, *,
                    strict: bool = False) -> list[dict]:
        if not self.configured:
            return []
        ok, tasks = self._snapshot(deadline)
        if not ok:
            if strict:
                raise RuntimeError(self.detail or "Gopeed could not be read")
            return []
        rows = []
        for task in tasks:
            status = task.get("status")
            if status in (_DONE, _ERROR):
                continue
            total, done, speed = self._progress(task)
            state = ("downloading" if status == _RUNNING
                     else "pausedDL" if status == _PAUSE else "queuedDL")
            rows.append({
                "id": f"gopeed:{task['id']}",
                "name": str(task.get("name") or ""),
                "state": state,
                "worker_active": status == _RUNNING,
                "progress": (min(done / total, 1.0) if total else 0.0),
                "dlspeed": speed,
                "eta": (int((total - done) / speed) if speed and total > done else 0),
                "size": total,
                "downloaded": done,
            })
        return rows

    def active_downloads(self) -> list[dict]:
        """ROMarr's unfinished tasks; raises when Gopeed cannot be read."""
        return self._unfinished(strict=True)

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        if deadline is None:
            deadline = time.monotonic() + 2
        return {row["id"]: {"progress": round(row["progress"] * 100, 1),
                            "eta": row["eta"], "speed": row["dlspeed"],
                            "dl_state": row["state"]}
                for row in self._unfinished(deadline)}

    def monitor_jobs(self, *, deadline: float | None = None) -> list[dict]:
        """Rich per-task progress for the dashboard monitor, inside `deadline`."""
        if deadline is None:
            deadline = time.monotonic() + 2
        return self._unfinished(deadline, strict=True)

    def failed_jobs(self) -> list[dict]:
        """Tasks Gopeed stopped with an error.

        Gopeed's task carries no reason, so an error is not blamed on the
        release: a host's hiccup and a dead link look the same.
        """
        if not self.configured:
            return []
        ok, tasks = self._snapshot()
        if not ok:
            return []
        return [{"id": f"gopeed:{task['id']}", "name": str(task.get("name") or ""),
                 "detail": "Gopeed stopped the download with an error",
                 "release_fault": False}
                for task in tasks if task.get("status") == _ERROR]

    def remove_download(self, download_id: str, *, delete_files: bool = False) -> bool:
        """Delete a ROMarr task; with `delete_files`, its files too (force)."""
        raw = str(download_id or "").strip()
        task_id = raw[len("gopeed:"):] if raw.startswith("gopeed:") else ""
        if not self.configured or not task_id:
            return False
        ok, tasks = self._snapshot(fresh=True)
        if not ok or not any(t.get("id") == task_id for t in tasks):
            return False
        done, _, reason = self._call(
            "delete", f"/api/v1/tasks/{quote(task_id, safe='')}",
            params={"force": "true" if delete_files else "false"})
        if not done:
            log.warning("Gopeed could not delete %s: %s", raw, reason)
            return False
        self._forget_snapshot()
        return True


CLIENT_TYPES = {
    KIND: {
        "label": "Gopeed",
        "protocol": "direct",
        "default_port": DEFAULT_PORT,
        "fields": _COMMON + [
            FIELD("api_token", "API Token", "secret", clearable=True,
                  help="The API Token from Gopeed's Settings > Advanced. "
                       "Sent as the X-Api-Token header."),
            FIELD("save_path", "Download Directory", default="/downloads/romarr",
                  help="A folder as Gopeed sees it. Each release gets its own "
                       "subfolder in here, and ROMarr imports from it."),
            FIELD("hoster_links", "Take file-host links", "bool", False,
                  help="Let ROMarr hand Gopeed a file host's page link. Off by "
                       "default: Gopeed downloads plain file URLs."),
        ] + _PATH_MAPPING_FIELDS,
    },
}


def build(cfg: dict, *, data_dir: str = "") -> Gopeed:
    """A Gopeed client from a stored configuration row."""
    client = Gopeed(GopeedConfig(
        base_url=base_url_for(cfg),
        api_token=str(cfg.get("api_token") or "").strip(),
        save_path=str(cfg.get("save_path") or "").strip(),
        hoster_links=_flag(cfg.get("hoster_links"), False),
    ))
    return _stamp(client, cfg, CLIENT_TYPES[KIND]["label"])
