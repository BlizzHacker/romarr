"""Mega-Debrid as a file-host link unlocker.

Mega-Debrid turns a link on a file host it supports (1fichier, Rapidgator…)
into a direct download URL. This client does that one job: a file-host link
from a source goes in through `hosters.HosterRoute`, is recorded in the
ledger, and `_resolve` asks `getLink` for the direct URL when the import sweep
fetches it.

**Magnets are not taken, on purpose.** Mega-Debrid's torrent API exists
(`uploadTorrent`, `getTorrents`, `getTorrent`), but neither of its two
official pages says what the finished torrent's link is -- the newer one
calls it `downloadLink`, the older one `ub_link`, and neither says whether it
is the file itself, an archive, or a file-host page that would need unlocking
in turn. The newer page's own `uploadTorrent` sample answers a magnet with
`"hash": null`, the very field `getTorrent` is documented to be called with.
A client built on that would be guessing, and a wrong guess imports an HTML
page under a ROM's name. So the row is registered under the ``hoster``
protocol: it never captures a torrent grab it would only refuse, and a
torrent client or another debrid service keeps those.

Two documentation pages disagree in places; where they do, this follows what
both show or what was confirmed against the live API:

* The token is the documented ``token`` query parameter, as every request
  example on both pages writes it (``api.php?action=...&token=...``).
* ``getLink``'s ``link`` is sent as a form field. The older page lists it
  among the "POST fields"; the newer one says POST bodies are JSON. Mister
  Download Manager's Mega-Debrid client sends a form body and reports that as
  checked against the real API (anefzaoui/misterdownloadmanager PR #485).

Every answer is ``{"response_code": "ok", ...}`` on success and carries a
``response_text`` otherwise -- with HTTP 200 either way, so the envelope is
read, not the status code.

API sources (read 2026-12-12):

* https://api.mega-debrid.eu/ -- base URL ``https://www.mega-debrid.eu/api.php``;
  the token comes from "a new Application in your profile page / Api keys
  section"; ``getUserHistory``, ``getHostersList`` (``hosters[]`` with
  ``domains[]``), the "Debrid a supported hoster link" call (``link`` ->
  ``debridLink``, ``filename``), and the torrent calls described above.
* https://www.mega-debrid.eu/index.php?lang=es&page=api -- the older page:
  the action is ``getLink`` with POST fields ``link`` (and ``password`` for a
  protected file); ``getUserHistory`` takes ``start``/``limit``; only premium
  accounts can debrid; "Token error, please log-in" when the token is
  refused; an IP is banned for some minutes after more than 50 requests a
  second.
* https://github.com/anefzaoui/misterdownloadmanager/pull/485 -- the
  form-body confirmation above.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from .downloaders import (
    DebridClient,
    DebridConfig,
    _basename_of,
    _debrid_fields,
    _DebridJob,
    _retry_after,
)

log = logging.getLogger(__name__)

KIND = "megadebrid"


@dataclass(frozen=True)
class MegaDebridConfig(DebridConfig):
    """A Mega-Debrid row: an application's API token and the save folder."""

    base_url: str = "https://www.mega-debrid.eu/api.php"


class MegaDebrid(DebridClient):
    """Mega-Debrid, unlocking file-host links on the operator's account."""

    #: Not "torrent": `pick_client` hands a torrent grab to the first
    #: configured torrent client, and a row that refuses magnets would fail
    #: every one of them. `HosterRoute` finds it by `takes_hoster_links`.
    protocol = "hoster"
    name = "Mega-Debrid"
    LEDGER = ".romarr-megadebrid.json"
    DEFAULT_URL = MegaDebridConfig.base_url
    DONE_STATE = "unlocked"
    takes_hoster_links = True
    TAKES_NAME = True

    #: The documented ban is for more than 50 requests a second; spacing
    #: calls a tenth of a second apart keeps a busy sweep far below it.
    MIN_INTERVAL = 0.1
    #: Retry-After fallback when a 429 or 503 carries none.
    BACKOFF = 60.0

    def __init__(self, config, session: requests.Session | None = None):
        super().__init__(config, session)
        self._submission = threading.local()
        self._answers = threading.local()
        self._throttle_lock = threading.Lock()
        self._next_call = 0.0
        self._cooldown_until = 0.0
        #: Ledger ids whose last unlock Mega-Debrid refused, with its words.
        #: Kept out of `active_downloads` so a dead link can be retired.
        self._refused: dict[str, str] = {}
        self.detail = ""

    @property
    def last_job_id(self) -> str:
        """Queue identity from this thread's most recent submission."""
        return getattr(self._submission, "job_id", "")

    @property
    def last_error(self) -> str:
        """Why this thread's last submission was refused, in plain words."""
        return getattr(self._submission, "error", "")

    @property
    def last_refusal(self) -> str:
        """Mega-Debrid's own words for this thread's last refused call."""
        return getattr(self._answers, "refusal", "")

    def _refuse(self, reason: str) -> bool:
        self._submission.job_id = ""
        self._submission.error = reason
        return False

    # -- talking to the service ---------------------------------------------

    def _headers(self) -> dict:
        # The token is the documented `token` query parameter, not a header.
        return {}

    def _throttle(self) -> None:
        with self._throttle_lock:
            wait = self._next_call - time.monotonic()
            if wait > 0:
                time.sleep(min(wait, self.MIN_INTERVAL))
            self._next_call = time.monotonic() + self.MIN_INTERVAL

    def _call(self, action: str, *, query: dict | None = None,
              data: dict | None = None):
        """One bounded call to `api.php`; the body when it says "ok", else None.

        A POST when `data` is given (the form fields), a GET otherwise. Never
        raises: a timeout, an HTML page or a 429 is "no answer", and a refusal
        is remembered in `last_refusal` with Mega-Debrid's own words.
        """
        self._answers.refusal = ""
        if self._probe_timed_out():
            return None
        if time.monotonic() < self._cooldown_until:
            self._last_api_error = True
            return None
        self._throttle()
        params = {"action": action, "token": self._config.api_token, **(query or {})}
        kwargs = {"params": params, "headers": self._headers(),
                  "timeout": self._request_timeout()}
        try:
            if data is not None:
                response = self._session.post(self._config.base_url, data=data, **kwargs)
            else:
                response = self._session.get(self._config.base_url, **kwargs)
        except requests.RequestException as err:
            # The class name only: a requests error message carries the URL,
            # and the URL carries the token.
            self._last_api_error = True
            log.warning("%s %s failed: %s", self.name, action, err.__class__.__name__)
            return None
        status = getattr(response, "status_code", 0)
        if status in (429, 503):
            headers = getattr(response, "headers", None) or {}
            wait = _retry_after(headers.get("Retry-After", ""), self.BACKOFF)
            self._cooldown_until = time.monotonic() + wait
            self._last_api_error = True
            log.warning("%s asked ROMarr to slow down; waiting %.0fs", self.name, wait)
            return None
        try:
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as err:
            self._last_api_error = True
            log.warning("%s %s failed: %s", self.name, action, err.__class__.__name__)
            return None
        if not isinstance(body, dict) or not body.get("response_code"):
            # No envelope is not a refusal: nothing says the link is dead,
            # so the job is "could not ask", like a timeout.
            self._answers.refusal = ""
            self._last_api_error = True
            return None
        if str(body.get("response_code") or "").lower() != "ok":
            text = str(body.get("response_text") or body.get("response_code") or "refused")
            self._answers.refusal = text[:200]
            if _is_token_refusal(text):
                # The account, not the link: "could not ask", like a timeout.
                self._last_api_error = True
                self.detail = ("Mega-Debrid refused the API token; create a new "
                               "Application under Profile -> API keys")
            log.warning("%s %s refused: %s", self.name, action, self._answers.refusal)
            return None
        return body

    def reachable(self) -> bool:
        """A token Mega-Debrid accepts answers `getUserHistory` with "ok".

        The one documented account read that takes the token; `limit` keeps
        the answer to a single row rather than the account's whole history.
        """
        if not self.configured:
            return False
        ok = self._call("getUserHistory", query={"limit": 1}) is not None
        if ok:
            self.detail = ""
        return ok

    def _host_domains(self) -> frozenset:
        """Every domain of every host in `getHostersList`."""
        body = self._call("getHostersList")
        hosters = body.get("hosters") if isinstance(body, dict) else None
        out = set()
        for spec in hosters if isinstance(hosters, list) else []:
            domains = spec.get("domains") if isinstance(spec, dict) else None
            for domain in domains if isinstance(domains, list) else []:
                if isinstance(domain, str) and domain.strip():
                    out.add(domain.strip().lower())
        return frozenset(out)

    # -- handing over a link --------------------------------------------------

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        """Record a file-host link; `completed` unlocks it with `getLink`."""
        del save_path
        self._submission.job_id = ""
        self._submission.error = ""
        if not self.configured:
            return self._refuse("Mega-Debrid needs an API token and a save path.")
        url = str(magnet_or_url or "")
        if not self._is_hoster_link(url):
            return self._refuse("Mega-Debrid takes file-host links only; send torrents "
                                "to a torrent client or another debrid service.")
        key = "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        title = str(name or "").strip() or _basename_of(url)
        if not self._remember(key, link=url, name=title):
            return self._refuse("ROMarr could not save the Mega-Debrid job.")
        self._submission.job_id = f"megadebrid:{key}"
        return True

    def _job_id_for_entry(self, entry) -> str:
        return f"megadebrid:{self._entry_id(entry)}"

    def _finished(self) -> list[_DebridJob]:
        """Every recorded link: a file host's file needs no cloud download.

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
                job_id=f"megadebrid:{key}", folder=f"megadebrid-{key[5:] or 'link'}"))
        return out

    def active_downloads(self) -> list[dict]:
        """Recorded links, less the ones Mega-Debrid last refused to unlock.

        The base reports every recorded link as active, which would keep a
        dead link's queue row "downloading" for ever; a link the service
        refused is left out so the stall timeout can retire it. A link that
        could not be asked about (timeout, 429) stays: not knowing is not a
        refusal.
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

    def _resolve(self, link) -> tuple[str, str]:
        """`getLink`: the direct URL and Mega-Debrid's name for the file."""
        url = str(link or "")
        key = "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        body = self._call("getLink", data={"link": url})
        if body is None:
            # A refused token is the account's problem, not the link's: the
            # job stays "active" until the operator fixes the token, rather
            # than being retired (and blocklisted) as a dead link.
            if self.last_refusal and not _is_token_refusal(self.last_refusal):
                self._refused[key] = self.last_refusal
            return "", ""
        # Surrounding quotes are dropped defensively: the field is documented
        # as the URL, and a quoted URL would otherwise be refused below.
        direct = str(body.get("debridLink") or "").strip().strip('"').strip()
        if not direct.lower().startswith(("https://", "http://")):
            # "ok" with no link is a malformed answer, not a dead link.
            self._last_api_error = True
            return "", ""
        self._refused.pop(key, None)
        name = os.path.basename(str(body.get("filename") or "").replace("\\", "/")).strip()
        return (name or _basename_of(direct)), direct

    def _fetch_links(self, links: list, target, *, fetch=True) -> bool:
        """Do not unlock a link again once its file is here.

        The base resolves before it looks at the disk, which would spend a
        `getLink` on every finished job at every sweep.
        """
        if fetch and links:
            recorded = self._recorded_links_for(target)
            names = [recorded.get(self._link_key(link), "") for link in links]
            if (all(names)
                    and len({os.path.normcase(n) for n in names}) == len(names)
                    and all((Path(target) / n).is_file() for n in names)):
                return True
        return super()._fetch_links(links, target, fetch=fetch)


def _is_token_refusal(text: str) -> bool:
    """Whether a refusal is about the token ("Token error, please log-in")."""
    return "token" in str(text or "").lower()


CLIENT_TYPES = {
    KIND: {
        "label": "Mega-Debrid",
        "protocol": "hoster",
        "default_port": 0,
        "fields": _debrid_fields(
            "Create an Application under your Mega-Debrid profile's API keys "
            "section and paste its token. Premium accounts only. Unlocks "
            "file-host links (1fichier, Rapidgator…); magnets go to a torrent "
            "client or another debrid service.",
            "/downloads/megadebrid", token_label="API Token"),
    },
}


def build(cfg: dict, *, data_dir: str = ""):
    """A Mega-Debrid client from a stored row, as build_client builds debrid rows.

    A cloud service has no host or port, so like every debrid branch of
    build_client this uses the service's own URL rather than base_url_for.
    """
    del data_dir
    client = MegaDebrid(MegaDebridConfig(
        api_token=str(cfg.get("api_token") or ""),
        save_path=str(cfg.get("save_path") or ""),
        base_url=MegaDebrid.DEFAULT_URL))
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or CLIENT_TYPES[KIND]["label"]
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client
