"""EasyDebrid as a download client: a debrid service that only serves its cache.

EasyDebrid is not a seedbox. Its API describes itself as one that looks up
"sources for cached states" and generates "debrid links for cached sources"
-- there is no call that starts a download, so a magnet it has not already
cached can never be fetched through it, however long ROMarr waits. That shapes
everything here:

* **`add` asks before it records.** `/link/lookup` says whether the magnet is
  cached. A torrent that is not is refused at grab time with a sentence that
  says so, instead of being recorded as a job that would sit in the queue
  until the stall timeout retired it.
* **A cached job is finished the moment it is added.** `/link/generate`
  returns every file with a URL, so the file list is written into the ledger
  at add time and `_finished` needs no API call at all after that.
* **A URL is minted per call.** Links are not stored; `_resolve` generates
  them again (one call per job, reused for a couple of minutes) only when a
  file is not on disk yet. Once a job's files are all here nothing is asked
  again, so an imported job does not cost an API call on every sweep.
* **The bodies are JSON.** Every POST takes `application/json`, unlike the
  form posts the other debrid services in downloaders.py use, so this client
  has its own request helper rather than `DebridClient._post`.

API sources (read 2026-12-12):

* https://easydebrid.com/apidoc/index.html -- the official reference: base URL
  `https://easydebrid.com/api/v1`; `GET /user/details` -> `{"id", "paid_until"}`;
  `POST /link/lookup` `{"urls": [...]}` -> `{"cached": [bool, ...]}`;
  `POST /link/generate` `{"url": ...}` -> `{"files": [{"filename",
  "directory": [...], "size", "url"}]}`; request bodies `application/json`;
  every user endpoint is marked "Authorizations: OAuth2".
* The reference does not spell out the header; the key is sent as an OAuth2
  bearer token (RFC 6750, https://www.rfc-editor.org/rfc/rfc6750), which is how
  StremThru's EasyDebrid client sends it:
  https://raw.githubusercontent.com/MunifTanjim/stremthru/main/store/easydebrid/client.go
  (`Authorization: Bearer <api key>`).
* No rate limit and no error format are documented, so a 429 or 503 is
  honoured through Retry-After and anything that is not the documented JSON
  is treated as "no answer".
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

from .downloaders import (
    DebridClient,
    DebridConfig,
    _debrid_fields,
    _DebridJob,
    _retry_after,
)

log = logging.getLogger(__name__)

KIND = "easydebrid"


@dataclass(frozen=True)
class EasyDebridConfig(DebridConfig):
    """An EasyDebrid row: the API key and the folder files are fetched into."""

    base_url: str = "https://easydebrid.com/api/v1"


class EasyDebrid(DebridClient):
    """EasyDebrid, which hands out links for torrents it already holds.

    Mirrors TorBox in downloaders.py, the closest existing service: each file
    has its own URL, so a job is staged under its own id and a collection
    torrent can be narrowed to the one file a MiNERVA row asks for.
    """

    name = "EasyDebrid"
    LEDGER = ".romarr-easydebrid.json"
    DEFAULT_URL = EasyDebridConfig.base_url
    DONE_STATE = "cached"
    #: There is no documented .torrent upload, so a Prowlarr download URL
    #: must be fetched by ROMarr and only a magnet handed over -- the LAN-only,
    #: key-carrying Prowlarr URL must never be sent to a cloud service.
    magnet_only = True
    TAKES_NAME = True
    selects_collection_files = True

    #: How long one /link/generate answer is reused. It is a cache of URLs
    #: the service just minted, kept only long enough to cover the files of
    #: one job in one sweep; nothing says how long EasyDebrid's links live.
    GENERATE_TTL = 120.0
    #: Retry-After fallback when a 429 or 503 carries none.
    BACKOFF = 60.0
    #: Magnets per /link/lookup call when checking several jobs at once.
    LOOKUP_BATCH = 50

    def __init__(self, config, session: requests.Session | None = None):
        super().__init__(config, session)
        self._submission = threading.local()
        self._memo_lock = threading.Lock()
        self._generated_memo: dict[str, tuple[float, list[dict]]] = {}
        self._cooldown_until = 0.0
        self.detail = ""

    # -- per-thread result of the last submission ---------------------------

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

    def _call(self, method: str, path: str, payload: dict | None = None):
        """One bounded JSON call; the decoded body, or None on any failure.

        Never raises: a timeout, a refused connection, an HTML error page or
        a 429 all come back as None, with `_last_api_error` set so the stall
        sweep reads "could not ask" rather than "not there".
        """
        if self._probe_timed_out():
            return None
        if time.monotonic() < self._cooldown_until:
            self._last_api_error = True
            return None
        kwargs = {"headers": self._headers(), "timeout": self._request_timeout()}
        if payload is not None:
            kwargs["json"] = payload
        send = self._session.post if method == "POST" else self._session.get
        try:
            response = send(f"{self._config.base_url}{path}", **kwargs)
        except requests.RequestException as err:
            self._last_api_error = True
            log.warning("%s %s %s failed: %s", self.name, method, path,
                        err.__class__.__name__)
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
            self.detail = "EasyDebrid refused the API key"
            log.warning("%s refused the API key (HTTP %s)", self.name, status)
            return None
        try:
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as err:
            self._last_api_error = True
            log.warning("%s %s %s failed: %s", self.name, method, path,
                        err.__class__.__name__)
            return None

    def reachable(self) -> bool:
        """`/user/details` answers with the account id for a working key.

        An account whose `paid_until` has passed still answers, so that date
        is read too: "connected" for a subscription that cannot generate a
        link is the inexplicable red dot this field exists to prevent.
        """
        if not self.configured:
            return False
        body = self._call("GET", "/user/details")
        if not isinstance(body, dict) or body.get("id") in (None, ""):
            return False
        paid = _paid_until(body.get("paid_until"))
        if paid is not None and paid < datetime.now(timezone.utc).date():
            self.detail = f"the EasyDebrid subscription ended on {paid.isoformat()}"
            return False
        self.detail = ""
        return True

    def _cached(self, magnets: list[str]) -> list[bool] | None:
        """`/link/lookup` for these magnets, in order; None if it did not say."""
        out: list[bool] = []
        for start in range(0, len(magnets), self.LOOKUP_BATCH):
            chunk = magnets[start:start + self.LOOKUP_BATCH]
            body = self._call("POST", "/link/lookup", {"urls": chunk})
            flags = body.get("cached") if isinstance(body, dict) else None
            if not isinstance(flags, list) or len(flags) != len(chunk):
                return None
            out.extend(flag is True for flag in flags)
        return out

    def _generate(self, magnet: str) -> list[dict] | None:
        """Every file of a cached magnet as `{"rel", "filename", "url"}`.

        `rel` joins the documented `directory` list and `filename`, which is
        the path a collection selection is compared against. Reused for
        GENERATE_TTL seconds so one job's files cost one call, not one each.
        """
        now = time.monotonic()
        with self._memo_lock:
            hit = self._generated_memo.get(magnet)
            if hit is not None and now - hit[0] < self.GENERATE_TTL:
                return hit[1]
        body = self._call("POST", "/link/generate", {"url": magnet})
        rows = body.get("files") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            return None
        files = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            filename = str(row.get("filename") or "").strip()
            if not filename:
                continue
            directory = row.get("directory")
            parts = [str(p) for p in directory if str(p)] if isinstance(directory, list) else []
            files.append({"rel": "/".join([*parts, filename]), "filename": filename,
                          "url": str(row.get("url") or "")})
        if not files:
            return None
        with self._memo_lock:
            # Drop what has expired so a long-running install does not keep
            # every URL it ever minted.
            for key in [k for k, (at, _) in self._generated_memo.items()
                        if now - at >= self.GENERATE_TTL]:
                del self._generated_memo[key]
            self._generated_memo[magnet] = (now, files)
        return files

    # -- handing over a release ---------------------------------------------

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        """Record a cached magnet as one of our jobs; refuse anything else."""
        del save_path
        self._submission.job_id = ""
        self._submission.error = ""
        if not self.configured:
            return self._refuse("EasyDebrid needs an API key and a save path.")
        magnet = str(magnet_or_url or "")
        if not magnet.lower().startswith("magnet:?"):
            return self._refuse("EasyDebrid only takes magnet links.")
        return self._submit(magnet, name=name)

    def add_magnet_selective(self, magnet: str, selected_file: str, *,
                             owned_selections=()) -> bool:
        """Record one file out of a cached collection magnet.

        EasyDebrid links every file separately, so ROMarr downloads only the
        chosen one: a MiNERVA row costs one game of disk and bandwidth, not
        the whole collection.
        """
        del owned_selections
        self._submission.job_id = ""
        self._submission.error = ""
        if not self.configured:
            return self._refuse("EasyDebrid needs an API key and a save path.")
        wanted = self._selection_path(selected_file)
        if not wanted:
            return self._refuse("the source did not provide a safe relative file path")
        if not str(magnet or "").lower().startswith("magnet:?"):
            return self._refuse("file selection requires a magnet link")
        return self._submit(str(magnet), select=wanted)

    def _submit(self, magnet: str, *, name: str = "", select: str = "") -> bool:
        from .retained_collection import magnet_hash

        ident = magnet_hash(magnet)
        if not ident:
            return self._refuse("the magnet carries no BitTorrent info hash")
        cached = self._cached([magnet])
        if cached is None:
            return self._refuse("EasyDebrid did not answer the cache check.")
        if not cached[0]:
            return self._refuse("EasyDebrid does not have this torrent cached; it only "
                                "serves torrents it already holds.")
        extra: dict = {"magnet": magnet, "name": name or _display_name(magnet) or ident}
        if select:
            extra["select"] = [select]
        files = self._generate(magnet)
        if files is not None:
            picked = self._pick(files, extra)
            if select and not picked:
                return self._refuse("the selected collection path did not match an "
                                    "EasyDebrid file")
            extra["files"] = picked
        # A failed generate is not a refusal: the lookup said cached, and
        # `_finished` asks for the file list again on the next sweep.
        if not self._remember(ident, **extra):
            return self._refuse("EasyDebrid has the torrent, but ROMarr could not save its job ID.")
        self._submission.job_id = self._job_id(ident, extra)
        return True

    def _pick(self, files: list[dict], entry) -> list[list[str]]:
        """The `[rel, filename]` pairs of `files` this job wants."""
        return [[f["rel"], f["filename"]] for f in files if self._selected(entry, f["rel"])]

    # -- the ledger and the queue ---------------------------------------------

    def _job_id(self, ident: str, entry) -> str:
        """Queue identity: one per selected file, since a collection is one hash."""
        key = self._selection_key(entry)
        return f"easydebrid:{ident}:{key}" if key else f"easydebrid:{ident}"

    def _job_id_for_entry(self, entry) -> str:
        return self._job_id(self._entry_id(entry), entry)

    def _failed_job_id(self, entry) -> str:
        return self._job_id(self._entry_id(entry), entry)

    def _magnet_for(self, ident: str) -> str:
        for entry in self._ours():
            if isinstance(entry, dict) and self._entry_id(entry) == ident and entry.get("magnet"):
                return str(entry["magnet"])
        return ""

    def _finished(self) -> list[_DebridJob]:
        """Every recorded job: a cached torrent is complete when it is added.

        The file list was written at add time, so this is a read of the
        ledger. A job recorded while /link/generate was not answering asks
        for it once here and keeps the answer.
        """
        out = []
        for entry in self._ours():
            if self._probe_timed_out():
                break
            if not isinstance(entry, dict) or entry.get("failed") or not entry.get("magnet"):
                continue
            ident = self._entry_id(entry)
            files = entry.get("files")
            if not isinstance(files, list) or not files:
                generated = self._generate(str(entry["magnet"]))
                if generated is None:
                    continue
                files = self._pick(generated, entry)
                if not files:
                    # The cached torrent does not hold the selected file, and
                    # never will: say so rather than wait for the stall sweep.
                    if entry.get("select"):
                        self._fail_selection(ident, entry)
                    continue
                self._update_entry(ident, entry.get("select"), files=files)
            links = [(ident, str(pair[0]), str(pair[1])) for pair in files
                     if isinstance(pair, (list, tuple)) and len(pair) == 2]
            if not links:
                continue
            key = self._selection_key(entry)
            folder = f"easydebrid-{ident}-{key}" if key else f"easydebrid-{ident}"
            out.append(_DebridJob(
                name=str(entry.get("name") or ident), links=links,
                info_hash=ident if re.fullmatch(r"[0-9a-f]{40}", ident) else "",
                job_id=self._job_id(ident, entry), folder=folder))
        return out

    def active_downloads(self) -> list[dict]:
        """Jobs EasyDebrid still has cached, so the stall sweep spares them.

        The base reports every finished job as active; here "finished" is a
        ledger read, so that would keep a job whose torrent fell out of the
        cache alive for ever. One /link/lookup call answers for all of them,
        read from the ledger -- not from `_finished`, which may have to
        generate links, and a job whose links could not be generated yet is
        still a job. If the lookup cannot be asked, every job is reported:
        an unanswered question must not retire a download.
        """
        if not self.configured:
            return []
        jobs = [(self._entry_id(e), e) for e in self._ours()
                if isinstance(e, dict) and e.get("magnet") and not e.get("failed")]
        if not jobs:
            return []
        wanted = sorted({str(entry["magnet"]) for _, entry in jobs})
        verdict = self._cached(wanted)
        cached = dict(zip(wanted, verdict)) if verdict is not None else None
        out = []
        for ident, entry in jobs:
            if cached is not None and not cached.get(str(entry["magnet"]), False):
                continue
            out.append({"id": self._job_id(ident, entry),
                        "name": str(entry.get("name") or ident),
                        "hash": ident if re.fullmatch(r"[0-9a-f]{40}", ident) else "",
                        "worker_active": True, "progress": 1.0})
        return out

    # -- fetching -------------------------------------------------------------

    def _resolve(self, link) -> tuple[str, str]:
        """A fresh URL for one file, matched by its path inside the torrent."""
        try:
            ident, rel, filename = link
        except (TypeError, ValueError):
            return "", ""
        magnet = self._magnet_for(str(ident))
        files = self._generate(magnet) if magnet else None
        for row in files or ():
            if row["rel"] == rel and row["url"].lower().startswith(("https://", "http://")):
                leaf = os.path.basename(str(filename).replace("\\", "/")).strip()
                return (leaf or row["filename"]), row["url"]
        return "", ""

    def _fetch_links(self, links: list, target, *, fetch=True) -> bool:
        """Skip the service entirely for a job whose files are all here.

        The base resolves every link before it looks at the disk, which for
        EasyDebrid means minting new URLs for an already-fetched job on every
        sweep. A job whose recorded files are all present is complete.
        """
        if fetch and links:
            recorded = self._recorded_links_for(target)
            names = [recorded.get(self._link_key(link), "") for link in links]
            if (all(names)
                    and len({os.path.normcase(n) for n in names}) == len(names)
                    and all((Path(target) / n).is_file() for n in names)):
                return True
        return super()._fetch_links(links, target, fetch=fetch)


def _paid_until(value) -> date | None:
    """`paid_until` as a date; None when absent or not the documented form."""
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _display_name(magnet: str) -> str:
    """The magnet's own `dn`, for a job handed over without a release title."""
    try:
        names = parse_qs(urlsplit(magnet).query).get("dn") or []
    except ValueError:
        return ""
    return str(names[0]).strip() if names else ""


CLIENT_TYPES = {
    KIND: {
        "label": "EasyDebrid",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From your EasyDebrid account dashboard. Cached torrents only: "
            "EasyDebrid serves a magnet it already holds and refuses the rest, "
            "so ROMarr checks the cache before it grabs.",
            "/downloads/easydebrid", token_label="API Key"),
    },
}


def build(cfg: dict, *, data_dir: str = ""):
    """An EasyDebrid client from a stored row, as build_client builds debrid rows.

    Cloud services have no host or port, so like every debrid branch of
    build_client this uses the service's own URL rather than base_url_for.
    """
    del data_dir
    client = EasyDebrid(EasyDebridConfig(
        api_token=str(cfg.get("api_token") or ""),
        save_path=str(cfg.get("save_path") or ""),
        base_url=EasyDebrid.DEFAULT_URL))
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or CLIENT_TYPES[KIND]["label"]
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client
