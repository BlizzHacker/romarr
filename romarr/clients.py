"""Download clients and RomM.

Deliberately thin. Everything interesting already happened in selection.py and
library.py; these are the pieces that talk to other people's daemons, and the
only thing worth being careful about is that credentials never end up in a log
or an API response.
"""

from __future__ import annotations

import base64
import datetime
import json
import logging
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import re
import requests

from .libraries import (DEFAULT_BACKGROUND_TIMEOUT, Game,
                        classify_provenance)

log = logging.getLogger(__name__)


def _release_date(value) -> str:
    """A provider release stamp as `YYYY-MM-DD`, or "" if it is not one.

    RomM serves this in three shapes depending on which provider filled it
    in: `metadatum.first_release_date` is milliseconds, `igdb_metadata`
    carries the same instant in seconds, and some providers hand back a
    plain string. Reading only one of them is why the shelf had a year for
    some games and nothing for others.

    UTC, deliberately. These are release dates, not moments -- rendering
    them in the server's local zone would slide a midnight-UTC date a day
    backwards for anybody west of Greenwich and put the wrong games on a
    calendar square.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)) and value > 0:
        # Seconds or milliseconds; no provider ships a 1970s-scale library
        # so the magnitude tells them apart unambiguously.
        stamp = value / 1000 if value > 10_000_000_000 else value
        try:
            return datetime.datetime.fromtimestamp(
                stamp, datetime.timezone.utc).date().isoformat()
        except (ValueError, OSError, OverflowError):
            return ""
    if isinstance(value, str) and value[:4].isdigit():
        # Already a date, in whatever precision the provider had. A bare
        # year is padded rather than dropped: knowing 1995 is worth more
        # than knowing nothing, and the calendar reports its own coverage.
        head = value[:10]
        if len(head) == 4:
            return f"{head}-01-01"
        if len(head) == 10 and head[4] == "-" and head[7] == "-":
            return head
    return ""


def _vocabulary(values) -> tuple[str, ...]:
    """A metadata list, interned, with the blanks and duplicates gone.

    Interned because these are a closed vocabulary repeated across a whole
    library -- 7,776 distinct company names spread over 166,548 rows on the
    library this was measured against. Without it every row holds its own
    copy of "Nintendo" and the shelf cache costs tens of megabytes to say
    the same few thousand words over and over.
    """
    out = []
    for value in values or ():
        if not isinstance(value, str):
            continue
        value = value.strip()
        if value and value not in out:
            out.append(sys.intern(value))
    return tuple(out)


# --------------------------------------------------------------- qBittorrent --

def _deselected(row: dict) -> bool:
    """Whether a torrent holds bytes but has none of them selected.

    `size` is what is selected and `total_size` is what the torrent holds, so
    the two disagreeing this way is the signature of every file having been
    marked "do not download" -- and it reads straight off the listing ROMarr
    already fetches, without a per-torrent call to find out.
    """
    return (not row.get("completed")
            and not row.get("size")
            and bool(row.get("total_size")))


@dataclass(frozen=True)
class QbitConfig:
    base_url: str
    username: str = ""
    # Credentials stay out of repr(): a config that reaches a log line or a
    # traceback must not carry the password or the API key with it.
    password: str = field(default="", repr=False)
    category: str = "romarr"
    timeout: int = 30
    # qBittorrent 5.2+ WebUI API key (``qbt_...``). When set it replaces the
    # username/password cookie login entirely.
    api_key: str = field(default="", repr=False)


class QbitAuthenticationError(requests.RequestException):
    """qBittorrent rejected configured credentials; no source list was read."""


#: Shown by Test when qBittorrent refuses the configured API key. Pre-5.2
#: builds have no API keys at all and answer a bearer header with the same
#: 403 as a wrong key, so the message names both causes and the way back.
QBIT_API_KEY_REJECTED = (
    "qBittorrent rejected the API key (HTTP {status}). API keys need "
    "qBittorrent 5.2 or newer: check the key under Tools > Options > WebUI, "
    "or empty the field to sign in with the username and password instead.")
QBIT_API_KEY_MALFORMED = (
    "The API key contains a line break, space, or invalid character. "
    "Paste it again from qBittorrent.")
QBIT_LOGIN_REJECTED = "qBittorrent rejected the username or password"


QBITTORRENT_ADD_CONFIRM_TIMEOUT = 10.0
QBITTORRENT_ADD_POLL_INTERVAL = 0.25
QBITTORRENT_FILE_METADATA_TIMEOUT = 120.0
QBITTORRENT_FILE_METADATA_POLL_INTERVAL = 0.25
QBITTORRENT_RESUME_CONFIRM_TIMEOUT = 10.0
QBITTORRENT_RESUME_POLL_INTERVAL = 0.25

_QBITTORRENT_PAUSED_STATES = frozenset({
    "pausedDL", "pausedUP", "stoppedDL", "stoppedUP",
})
_QBITTORRENT_RUNNING_STATES = frozenset({
    "downloading", "stalledDL", "queuedDL", "forcedDL",
    "uploading", "stalledUP", "queuedUP", "forcedUP",
})
_QBITTORRENT_TRANSITIONAL_STATES = frozenset({
    "checkingResumeData", "checkingDL", "checkingUP",
    "allocating", "moving", "metaDL", "forcedMetaDL",
})


def _normalise_torrent_path(value: str) -> str:
    """Return a safe, comparable relative torrent path or an empty string."""
    import posixpath

    raw = str(value or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    if (not raw or raw.startswith("/") or
            (len(raw) >= 2 and raw[1] == ":")):
        return ""
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return ""
    normal = posixpath.normpath(raw)
    if normal in ("", ".", "..") or normal.startswith("../"):
        return ""
    return normal.casefold()


def _row_has_tag(row: dict, tag: str) -> bool:
    tags = row.get("tags", "")
    if isinstance(tags, str):
        return tag in {part.strip() for part in tags.split(",")}
    if isinstance(tags, (list, tuple, set)):
        return tag in {str(part).strip() for part in tags}
    return False


def _row_matches_infohash(row: dict, infohash: str) -> bool:
    """Match the magnet identity even when qBittorrent uses a truncated v2 ID."""
    field = "infohash_v2" if len(infohash) == 64 else "infohash_v1"
    reported = str(row.get(field) or "").lower()
    if reported:
        return reported == infohash
    torrent_id = str(row.get("hash") or "").lower()
    return torrent_id in (infohash, infohash[:40])


class QBittorrent:
    """Just enough of the WebUI API to add a torrent and watch it finish."""

    # Declared so the service can pick a client by protocol without knowing
    # which class it is holding -- see downloaders.pick_client.
    protocol = "torrent"
    name = "qBittorrent"

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def __init__(self, config: QbitConfig, session: requests.Session | None = None):
        """Initialize a qBittorrent API client with its config and HTTP session."""
        self._config = config
        self._session = session or requests.Session()
        key = (config.api_key or "").strip()

        self._bad_key = bool(key) and not re.fullmatch(r"[!-~]+", key)
        self._has_key = bool(key) and not self._bad_key
        self._bearer_auth = None
        #: Why the last reachable() check failed (or what answered when it
        #: passed), for the Download Clients Test line. Never holds a secret.
        self.detail = ""
        if self._bad_key:
            log.warning("qbittorrent API key is malformed")
        elif key:
            header = f"Bearer {key}"

            def bearer(request):
                request.headers["Authorization"] = header
                return request
            self._bearer_auth = bearer

        self._authed = False
        self._added = threading.local()
        self._selection_lock = threading.RLock()
        self.owned_torrents_provider = lambda: ()
        self._selective_hashes = set()
        self._resumed_at: dict[str, float] = {}

    @staticmethod
    def _resumed_key(torrent_hash: str) -> str:
        """Normalize a torrent infohash for resume-grace tracking."""
        return str(torrent_hash or "").strip().casefold()

    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    @property
    def last_retained_hash(self):
        return getattr(self._added, "retained_hash", "")

    @property
    def last_collection_created(self) -> bool:
        """Whether the last selection confirmed a new, exclusively owned torrent."""
        return getattr(self._added, "collection_created", False)

    @property
    def last_selected_file(self) -> dict:
        return dict(getattr(self._added, "selected_file", {}))

    @property
    def last_error(self) -> str:
        return getattr(self._added, "error", "")

    @property
    def _uses_login(self) -> bool:
        """Whether auth is a cookie session (vs. API key or no auth at all)."""
        return bool(self._config.username) and not (self._has_key or self._bad_key)

    def _url(self, path: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/api/v2/{path.lstrip('/')}"

    def _deadline_timeout(self, deadline: float | None,
                          fallback: float | None = None) -> float:
        """Return bounded request timeout before `deadline`, raising on expiry."""
        base = float(self._config.timeout if fallback is None else fallback)
        if deadline is None:
            return base
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.Timeout("qBittorrent probe deadline exceeded")
        return max(0.01, min(base, remaining))

    def login(self, *, _deadline: float | None = None) -> bool:
        """Authenticate with qBittorrent WebUI, honoring any active probe deadline."""
        # A qBittorrent with WebUI auth disabled for localhost answers every
        # endpoint without a session cookie, so a failed login is not fatal.
        # An API key needs no login either: it rides on every request.
        if self._bad_key:
            return False
        if not self._uses_login:
            self._authed = True
            return True
        response = self._session.post(
            self._url("auth/login"),
            data={"username": self._config.username, "password": self._config.password},
            timeout=self._deadline_timeout(_deadline),
        )
        self._authed = response.ok and (response.status_code == 204 or response.text.strip() == "Ok.")
        if not self._authed:
            log.warning("qbittorrent login rejected (status %s)", response.status_code)
        return self._authed

    def _get(self, path: str, **kwargs):
        """GET once more after qBittorrent expires the WebUI session.

        qBittorrent's SID has a finite lifetime, while ROMarr keeps this
        client for the life of the process.  Without the retry, the first
        expired SID turns every health check and import poll into a permanent
        401/403 until ROMarr is restarted.
        """
        deadline = kwargs.pop("_deadline", None)
        base_timeout = kwargs.get("timeout")
        req_kwargs = dict(kwargs)
        if self._bad_key:
            raise QbitAuthenticationError(QBIT_API_KEY_MALFORMED)
        if self._bearer_auth is not None:
            req_kwargs["auth"] = self._bearer_auth
        if deadline is not None:
            req_kwargs["timeout"] = self._deadline_timeout(deadline, base_timeout)
        response = self._session.get(self._url(path), **req_kwargs)
        if response.status_code not in (401, 403) or not self._uses_login:
            return response
        self._authed = False
        logged_in = self.login() if deadline is None else self.login(_deadline=deadline)
        if not logged_in:
            return response
        if deadline is not None:
            req_kwargs["timeout"] = self._deadline_timeout(deadline, base_timeout)
        return self._session.get(self._url(path), **req_kwargs)

    def _post(self, path: str, **kwargs):
        """POST once more after refreshing an expired WebUI session."""
        deadline = kwargs.pop("_deadline", None)
        base_timeout = kwargs.get("timeout")
        req_kwargs = dict(kwargs)
        if self._bad_key:
            raise QbitAuthenticationError(QBIT_API_KEY_MALFORMED)
        if self._bearer_auth is not None:
            req_kwargs["auth"] = self._bearer_auth
        if deadline is not None:
            req_kwargs["timeout"] = self._deadline_timeout(deadline, base_timeout)
        response = self._session.post(self._url(path), **req_kwargs)
        if response.status_code not in (401, 403) or not self._uses_login:
            return response
        self._authed = False
        logged_in = self.login() if deadline is None else self.login(_deadline=deadline)
        if not logged_in:
            return response
        if deadline is not None:
            req_kwargs["timeout"] = self._deadline_timeout(deadline, base_timeout)
        return self._session.post(self._url(path), **req_kwargs)

    def _already_owned(self, row: dict) -> bool:
        """Check request tags, retained selections and persisted DAT source ownership."""
        tags = row.get("tags", "")
        parts = tags.split(",") if isinstance(tags, str) else tags if isinstance(tags, (list, tuple, set)) else []
        selective_hashes = {str(h or "").strip().lower() for h in self._selective_hashes}
        identity = str(row.get("hash") or "").strip().lower()
        return (identity in selective_hashes
                or identity in self.owned_torrents_provider()
                or any(str(part).strip().startswith("romarr-") for part in parts))

    def _remove_torrent_tag(self, torrent_hash: str, tag: str) -> None:
        """Remove only this attempt's adoption tag after an incomplete attach."""
        try:
            removed = self._post(
                "torrents/removeTags",
                data={"hashes": torrent_hash, "tags": tag},
                timeout=self._config.timeout,
            )
            if not removed.ok:
                log.warning("qbittorrent removeTags failed for %s: %s",
                            torrent_hash[:12], removed.status_code)
        except requests.RequestException:
            log.warning("qbittorrent removeTags error for %s", torrent_hash[:12])

    def _rollback_duplicate_attach(self, torrent_hash: str, tag: str, *,
                                   remove_tag: bool,
                                   restore_category: str | None) -> None:
        """Undo this attempt's tag and category changes after an incomplete attach."""
        if remove_tag:
            self._remove_torrent_tag(torrent_hash, tag)
        if restore_category is not None:
            try:
                restored = self._post(
                    "torrents/setCategory",
                    data={"hashes": torrent_hash, "category": restore_category},
                    timeout=self._config.timeout,
                )
                if not restored.ok:
                    log.warning("qbittorrent category restore failed for %s: %s",
                                torrent_hash[:12], restored.status_code)
            except requests.RequestException:
                log.warning("qbittorrent category restore error for %s", torrent_hash[:12])

    def _adopt_duplicate_magnet(self, magnet_or_url: str, tag: str,
                                category: str | None = None) -> bool:
        """Attach an existing unowned qBittorrent torrent atomically."""
        if not str(magnet_or_url or "").startswith("magnet:"):
            return False
        from .retained_collection import magnet_hash

        infohash = magnet_hash(magnet_or_url)
        if not infohash:
            return False
        with self._selection_lock:
            try:
                existing = [row for row in self.torrents()
                            if _row_matches_infohash(row, infohash)]
            except (requests.RequestException, QbitAuthenticationError,
                    ValueError, KeyError, TypeError):
                return False
            if len(existing) != 1:
                return False
            if self._already_owned(existing[0]):
                # Another request (or a retained collection) already tracks
                # it; a second tag would make both imports ambiguous.
                log.warning("qbittorrent duplicate is already tracked by ROMarr; not attaching")
                return False
            torrent_hash = str(existing[0].get("hash") or "").strip()
            if not torrent_hash:
                return False
            original_category = str(existing[0].get("category") or "").strip()
            restore_cat = (original_category
                           if original_category != (category or self._config.category) else None)
            tag_added = False
            category_changed = False
            try:
                tagged = self._post(
                    "torrents/addTags",
                    data={"hashes": torrent_hash, "tags": tag},
                    timeout=self._config.timeout,
                )
                if tagged is None or not tagged.ok:
                    return False
                tag_added = True
                categorized = self._post(
                    "torrents/setCategory",
                    data={"hashes": torrent_hash,
                          "category": (category or self._config.category)},
                    timeout=self._config.timeout,
                )
                if categorized is None or not categorized.ok:
                    self._rollback_duplicate_attach(
                        torrent_hash, tag, remove_tag=True, restore_category=None)
                    return False
                category_changed = True
                try:
                    check = self._get(
                        "torrents/info", params={"tag": tag},
                        timeout=self._config.timeout,
                    )
                    rows = check.json() if check.ok else []
                except (requests.RequestException, ValueError):
                    rows = []
                matches = [
                    row for row in rows
                    if isinstance(row, dict)
                    and _row_has_tag(row, tag)
                    and _row_matches_infohash(row, infohash)
                    and (row.get("category") or "") == (category or self._config.category)
                ]
                if len(matches) == 1:
                    self._added.job_id = "qbit-tag:" + tag
                    log.info("attached request to existing qBittorrent torrent %s",
                             torrent_hash[:12])
                    return True
                self._rollback_duplicate_attach(
                    torrent_hash, tag, remove_tag=True, restore_category=restore_cat)
                return False
            except requests.RequestException:
                self._rollback_duplicate_attach(
                    torrent_hash, tag,
                    remove_tag=tag_added,
                    restore_category=restore_cat if category_changed else None)
                return False

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            category: str | None = None) -> bool:
        """Add a torrent, attaching a verified duplicate to this request."""
        self._added.job_id = ""
        self._added.error = ""
        if not self._authed:
            self.login()
        tag = "romarr-" + secrets.token_hex(12)
        data = {"urls": magnet_or_url, "category": category or self._config.category,
                "tags": tag}
        if save_path:
            data["savepath"] = save_path
        response = self._post("torrents/add", data=data, timeout=self._config.timeout)
        if response.status_code == 409 and self._adopt_duplicate_magnet(magnet_or_url, tag, category):
            return True
        if not response.ok:
            log.warning("qbittorrent add failed: %s", response.status_code)
            return False
        if str(getattr(response, "text", "") or "").strip().lower().startswith("fails"):
            self._added.error = "qBittorrent did not accept the torrent"
            return False
        self._added.job_id = "qbit-tag:" + tag
        return True

    def add_torrent_file(self, torrent: bytes, *,
                         save_path: str | None = None, category: str | None = None) -> bool:
        """Upload a locally fetched .torrent and confirm qBittorrent added it.

        Prowlarr links are only reachable from ROMarr's network and carry its
        API key. The file upload path keeps that URL and key on this host.
        """
        if not torrent:
            return False
        if not self._authed:
            self.login()
        tag = "romarr-" + secrets.token_hex(12)
        self._added.job_id = ""
        data = {"category": category or self._config.category, "tags": tag}
        if save_path:
            data["savepath"] = save_path
        try:
            response = self._post(
                "torrents/add", data=data,
                files={"torrents": ("romarr.torrent", torrent,
                                    "application/x-bittorrent")},
                timeout=self._config.timeout)
        except requests.RequestException as err:
            log.warning("qbittorrent torrent upload failed: %s",
                        err.__class__.__name__)
            return False
        if not response.ok:
            log.warning("qbittorrent torrent upload failed: %s",
                        response.status_code)
            return False

        deadline = time.monotonic() + QBITTORRENT_ADD_CONFIRM_TIMEOUT
        while True:
            try:
                response = self._get(
                    "torrents/info", params={"tag": tag},
                    timeout=self._config.timeout)
                rows = response.json() if response.ok else []
            except (requests.RequestException, ValueError):
                rows = []
            if isinstance(rows, list) and any(
                    tag in (set(value.strip() for value in row.get("tags", "").split(","))
                            if isinstance(row.get("tags"), str)
                            else set(str(value) for value in (row.get("tags") or [])))
                    for row in rows if isinstance(row, dict)):
                self._added.job_id = "qbit-tag:" + tag
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning("qbittorrent did not confirm the uploaded torrent")
                return False
            time.sleep(min(QBITTORRENT_ADD_POLL_INTERVAL, remaining))

    def add_magnet_selective(self, magnet: str, file_path: str, *,
                             save_path: str | None = None,
                             owned_selections=None) -> bool:
        with self._selection_lock:
            return self._add_magnet_selective(magnet, file_path, save_path=save_path,
                                              owned_selections=owned_selections)

    def _add_magnet_selective(self, magnet: str, file_path: str, *,
                              save_path=None, owned_selections=None) -> bool:
        """Add a magnet paused, select one exact file, then resume it.

        Failure never falls back to an ordinary add: a newly-created torrent
        is removed while paused whenever ROMarr can identify it by its unique
        tag. This is intended for collection-backed sources such as MiNERVA,
        whose search rows identify one file inside a much larger torrent.
        """
        self._added.job_id = ""
        self._added.error = ""
        self._added.selected_file = {}
        self._added.retained_hash = ""
        self._added.collection_created = False
        if not str(magnet or "").startswith("magnet:"):
            self._added.error = "file selection requires a magnet link"
            return False
        wanted_path = _normalise_torrent_path(file_path)
        if not wanted_path:
            self._added.error = "the source did not provide a safe relative file path"
            return False
        try:
            if not self._authed and not self.login():
                self._added.error = "qBittorrent authentication failed"
                return False
        except requests.RequestException:
            self._added.error = "qBittorrent authentication failed"
            return False

        from .retained_collection import magnet_hash
        torrent_hash = magnet_hash(magnet)
        if torrent_hash:
            try:
                existing = [row for row in self.torrents()
                            if _row_matches_infohash(row, torrent_hash)]
                if len(existing) > 1:
                    self._added.error = "ambiguous retained collection; review ownership"
                    return False
                if existing:
                    return self._reuse_collection(existing[0], wanted_path, owned_selections or [])
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                self._added.error = f"retained collection needs review: {exc}"
                return False
        tag = "romarr-collection-" + secrets.token_hex(12)
        data = {"urls": magnet, "category": self._config.category,
                "tags": tag, "paused": "false", "stopped": "false",
                "stopCondition": "MetadataReceived",
                "contentLayout": "NoSubfolder"}
        if save_path:
            data["savepath"] = save_path
        try:
            response = self._post(
                "torrents/add", data=data, timeout=self._config.timeout)
        except requests.RequestException as err:
            self._added.error = (
                f"qBittorrent did not accept a paused magnet ({err.__class__.__name__})")
            return False
        # Older WebUIs return Ok. or Fails.; newer ones return JSON.
        # Confirm the add by querying its unique tag before touching priorities.
        if not response.ok or response.text.strip().casefold() == "fails.":
            self._added.error = (
                f"qBittorrent did not accept the paused magnet (HTTP {response.status_code})")
            return False

        request_timeout = min(max(int(self._config.timeout), 1), 5)
        deadline = time.monotonic() + QBITTORRENT_ADD_CONFIRM_TIMEOUT
        owned_hash = ""
        while time.monotonic() < deadline:
            try:
                response = self._get("torrents/info", params={"tag": tag},
                                     timeout=request_timeout)
                rows = response.json() if response.ok else []
            except (requests.RequestException, ValueError):
                rows = []
            tagged = [row for row in rows
                      if isinstance(row, dict) and _row_has_tag(row, tag)]
            if len(tagged) > 1:
                self._added.error = "qBittorrent returned multiple torrents for the new tag"
                return False
            if tagged:
                owned_hash = str(tagged[0].get("hash") or "")
                tags = {t.strip() for t in str(tagged[0].get("tags") or "").split(",") if t.strip()}
                if tags != {tag} or tagged[0].get("category") != self._config.category:
                    self._added.error = "new torrent ownership/category changed; data retained for review"
                    return False
                state = str(tagged[0].get("state") or "")
                if not owned_hash:
                    break
                if torrent_hash and not _row_matches_infohash(tagged[0], torrent_hash):
                    self._added.error = "new torrent hash does not match the magnet; review required"
                    return False
                # Accept states where metadata is being fetched, queued, checking, paused or stopped (#114)
                if state not in {"pausedDL", "pausedUP", "stoppedDL", "stoppedUP",
                                 "metaDL", "queuedDL", "checkingResumeData"}:
                    self._added.error = (
                        "qBittorrent did not confirm the new torrent is paused")
                    try:
                        self.delete_torrent(owned_hash)
                    except requests.RequestException:
                        log.warning("could not remove unpaused Minerva torrent %s",
                                    owned_hash[:12])
                    return False
                break
            time.sleep(min(QBITTORRENT_ADD_POLL_INTERVAL,
                           max(0.0, deadline - time.monotonic()))
                       )
        if not owned_hash:
            self._added.error = (
                "qBittorrent did not confirm the new paused torrent")
            return False

        def fail(message: str) -> bool:
            self._added.error = message
            try:
                current = [r for r in self.torrents() if r.get("hash") == owned_hash]
                if (len(current) != 1 or current[0].get("category") != self._config.category
                        or {t.strip() for t in str(current[0].get("tags") or "").split(",") if t.strip()} != {tag}):
                    self._added.error += "; ownership changed, data retained for review"
                    return False
                if not self.delete_torrent(owned_hash):
                    log.warning("could not remove paused unselected torrent %s",
                                owned_hash[:12])
            except requests.RequestException:
                log.warning("could not remove paused unselected torrent %s",
                            owned_hash[:12])
            return False

        def still_paused(timeout: float = 15.0) -> bool:
            poll_deadline = time.monotonic() + timeout
            while time.monotonic() <= poll_deadline:
                try:
                    response = self._get(
                        "torrents/info", params={"tag": tag},
                        timeout=request_timeout)
                    rows = response.json() if response.ok else []
                except (requests.RequestException, ValueError):
                    rows = []
                tagged_rows = [row for row in rows
                               if isinstance(row, dict) and _row_has_tag(row, tag)]
                if (len(tagged_rows) == 1
                        and str(tagged_rows[0].get("hash") or "") == owned_hash
                        and tagged_rows[0].get("category") == self._config.category
                        and {t.strip() for t in str(tagged_rows[0].get("tags") or "").split(",") if t.strip()} == {tag}
                        and str(tagged_rows[0].get("state") or "")
                        in {"pausedDL", "pausedUP", "stoppedDL", "stoppedUP"}):
                    return True
                time.sleep(0.5)
            return False

        metadata_deadline = time.monotonic() + QBITTORRENT_FILE_METADATA_TIMEOUT
        files = []
        while time.monotonic() < metadata_deadline:
            try:
                response = self._get(
                    "torrents/files", params={"hash": owned_hash},
                    timeout=request_timeout)
                if response.ok:
                    body = response.json()
                    files = ([row for row in body if isinstance(row, dict)]
                             if isinstance(body, list) else [])
                    if files:
                        break
                elif response.status_code not in (404, 409):
                    return fail("qBittorrent could not list torrent files")
            except (requests.RequestException, ValueError):
                pass
            time.sleep(min(QBITTORRENT_FILE_METADATA_POLL_INTERVAL,
                           max(0.0, metadata_deadline - time.monotonic())))
        if not files:
            return fail("qBittorrent did not provide torrent metadata in time")

        def _matches_minerva_path(entry_name: str, target: str) -> bool:
            norm = _normalise_torrent_path(entry_name)
            if norm == target:
                return True
            parts = norm.split("/", 1)
            if len(parts) == 2 and parts[1] == target:
                return True
            return False

        matches = [
            row for row in files
            if _matches_minerva_path(str(row.get("name") or ""), wanted_path)
        ]
        if len(matches) != 1:
            return fail(
                "the selected Minerva path did not match exactly one qBittorrent file")
        # Reassert and verify the paused state immediately before changing
        # priorities; another controller could have resumed it during metadata
        # lookup.
        try:
            if not self.pause_torrent(owned_hash) or not still_paused():
                return fail("qBittorrent did not stay paused for file selection")
            selected_id = int(matches[0]["index"])
            file_ids = [int(row["index"]) for row in files]
        except (KeyError, TypeError, ValueError):
            return fail("qBittorrent returned an invalid torrent file list")
        if len(set(file_ids)) != len(file_ids) or selected_id not in file_ids:
            return fail("qBittorrent returned ambiguous file indexes")

        priorities = {file_id: (1 if file_id == selected_id else 0)
                      for file_id in file_ids}
        try:
            if not self.set_file_priorities(owned_hash, priorities):
                return fail("qBittorrent refused the exact file selection")
            # Verify the server accepted the all-off-then-one-on selection
            # before resuming. A 200 response alone is not proof.
            verify = self.torrent_files(owned_hash)
        except (requests.RequestException, ValueError):
            return fail("qBittorrent could not verify the exact file selection")
        verify_ids = [str(row.get("index", "")) for row in verify]
        if (len(verify_ids) != len(verify)
                or any(not value.isdigit() for value in verify_ids)
                or len(set(verify_ids)) != len(verify_ids)):
            return fail("qBittorrent returned ambiguous file indexes")
        try:
            verified = {
                int(row["index"]): int(row.get("priority", -1))
                for row in verify
            }
        except (TypeError, ValueError):
            return fail("qBittorrent returned invalid file priorities")
        if verified != priorities:
            return fail("qBittorrent did not apply the exact file priorities")
        selected = matches[0]
        verified_selected = [row for row in verify if int(row["index"]) == selected_id]
        if (len(verified_selected) != 1
                or verified_selected[0].get("name") != selected.get("name")
                or verified_selected[0].get("size") != selected.get("size")):
            return fail("qBittorrent changed the selected file identity")
        try:
            if not still_paused():
                return fail("qBittorrent left the paused state before selection completed")
            if not self.resume_torrent(owned_hash):
                return fail("qBittorrent refused to resume the selected file")
        except requests.RequestException:
            return fail("qBittorrent failed while resuming the selected file")
        resumed_row, confirmed = self._await_resumed_row(owned_hash, tag=tag)
        if not confirmed:
            self._resumed_at[self._resumed_key(owned_hash)] = time.monotonic()
            log.warning(
                "qBittorrent accepted resume for %s, but state stayed %r within %.1fs",
                owned_hash[:12],
                (resumed_row or {}).get("state", ""),
                QBITTORRENT_RESUME_CONFIRM_TIMEOUT,
            )
        self._added.selected_file = {
            "path": str(selected.get("name") or ""), "index": selected_id,
            "size": selected.get("size"), "hash": owned_hash,
        }
        self._added.job_id = "qbit-tag:" + tag
        if resumed_row is not None:
            tags = {part.strip() for part in str(resumed_row.get("tags") or "").split(",")
                    if part.strip()}
            self._added.collection_created = (
                tags == {tag} and resumed_row.get("category") == self._config.category)
        self._added.error = ""
        return True

    def _recently_resumed(self, torrent_hash: str) -> bool:
        """Whether ROMarr resumed `torrent_hash` within the confirmation grace window."""
        key = self._resumed_key(torrent_hash)
        stamp = self._resumed_at.get(key)
        if stamp is None:
            return False
        if (time.monotonic() - stamp) < QBITTORRENT_RESUME_CONFIRM_TIMEOUT:
            return True
        self._resumed_at.pop(key, None)
        return False

    def _await_resumed_row(self, torrent_hash: str, *, tag: str = "",
                           timeout: float | None = None) -> tuple[dict | None, bool]:
        """Poll read-only `torrents/info` until the torrent leaves paused/transitional states."""
        wait_timeout = QBITTORRENT_RESUME_CONFIRM_TIMEOUT if timeout is None else max(0.0, float(timeout))
        request_timeout = min(max(int(self._config.timeout), 1), 5)
        deadline = time.monotonic() + wait_timeout
        key = self._resumed_key(torrent_hash)
        last_row: dict | None = None
        while True:
            try:
                if tag:
                    response = self._get(
                        "torrents/info",
                        params={"tag": tag},
                        timeout=request_timeout,
                        _deadline=deadline,
                    )
                    rows = response.json() if response.ok else []
                    matched = [
                        row for row in (rows if isinstance(rows, list) else [])
                        if isinstance(row, dict)
                        and _row_has_tag(row, tag)
                        and self._resumed_key(str(row.get("hash") or "")) == key
                    ]
                else:
                    matched = [
                        row for row in self.torrents(
                            timeout=request_timeout, _deadline=deadline
                        )
                        if self._resumed_key(str(row.get("hash") or "")) == key
                    ]
            except (QbitAuthenticationError, requests.RequestException, ValueError):
                matched = []
            if len(matched) == 1:
                last_row = matched[0]
                if str(last_row.get("state") or "") in _QBITTORRENT_RUNNING_STATES:
                    self._resumed_at.pop(key, None)
                    return last_row, True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last_row, False
            time.sleep(min(QBITTORRENT_RESUME_POLL_INTERVAL, remaining))

    def _collection_owners(self, row, owners, *, timeout: float | None = None,
                           _deadline: float | None = None):
        """Fetch files and live torrent metadata and validate retained collection ownership."""
        from .retained_collection import validate_owners
        torrent_hash = str(row.get("hash") or "")
        if _deadline is not None:
            files = self.torrent_files(torrent_hash, timeout=timeout, _deadline=_deadline)
            torrent_rows = self.torrents(timeout=timeout, _deadline=_deadline)
        elif timeout is not None:
            files = self.torrent_files(torrent_hash, timeout=timeout)
            torrent_rows = self.torrents(timeout=timeout)
        else:
            files = self.torrent_files(torrent_hash)
            torrent_rows = self.torrents()
        fresh = [r for r in torrent_rows if str(r.get("hash") or "") == torrent_hash]
        if len(fresh) != 1:
            raise ValueError("retained torrent disappeared or became ambiguous")
        validate_owners(fresh[0], files, owners, getattr(self, "romarr_id", ""), self._config.category)
        return files

    def _reuse_collection(self, row, wanted, owners):
        """Select one more file on an existing retained collection torrent without resetting prior selections."""
        fresh = [r for r in self.torrents() if r.get("hash") == row.get("hash")]
        if len(fresh) != 1:
            raise ValueError("retained torrent disappeared")
        row = fresh[0]
        torrent_hash = str(row["hash"])
        if self._resumed_key(torrent_hash) in self.owned_torrents_provider():
            raise ValueError("torrent belongs to an active DAT source job")
        files = self._collection_owners(row, owners)
        self._added.retained_hash = torrent_hash
        state = str(row.get("state") or "")
        if state in _QBITTORRENT_TRANSITIONAL_STATES or (
                state in _QBITTORRENT_PAUSED_STATES and self._recently_resumed(torrent_hash)):
            updated_row, confirmed = self._await_resumed_row(torrent_hash)
            if updated_row is not None:
                row = updated_row
                state = str(row.get("state") or "")
            if confirmed:
                files = self._collection_owners(row, owners)
        if state in _QBITTORRENT_PAUSED_STATES:
            self._resumed_at.pop(self._resumed_key(torrent_hash), None)
            self._added.error = "Retained collection is stopped. Use Resume retained torrent in Queue, then retry this grab."
            return False
        if state not in _QBITTORRENT_RUNNING_STATES:
            self._added.error = "retained collection is not ready for selection; review its downloader state"
            return False
        matches = [f for f in files if _normalise_torrent_path(f.get("name", "")) == wanted
                   or _normalise_torrent_path(f.get("name", "")).partition("/")[2] == wanted]
        if len(matches) != 1:
            self._added.error = "selected path did not match exactly one retained collection file"
            return False
        chosen = matches[0]
        before = {int(f["index"]): int(f["priority"]) for f in files}
        index = int(chosen["index"])
        if int(chosen.get("size") or 0) <= 0:
            self._added.error = "selected file size is missing; review collection metadata"
            return False
        if not before[index] and not self.set_file_priorities(torrent_hash, {index: 1}):
            self._added.error = "additive selection failed; existing data retained for review"
            return False
        after = self._collection_owners(row, owners)
        expected = dict(before)
        expected[index] = before[index] or 1
        if ({int(f["index"]): int(f["priority"]) for f in after} != expected
                or not any(f.get("index") == chosen["index"] and f.get("name") == chosen.get("name")
                           and f.get("size") == chosen.get("size") for f in after)):
            self._added.error = "collection changed during additive selection; retained for review"
            return False
        tag = "romarr-collection-" + secrets.token_hex(12)
        response = self._post("torrents/addTags", data={"hashes": torrent_hash, "tags": tag}, timeout=self._config.timeout)
        if not response.ok:
            self._added.error = "could not tag the new request; additive selection retained for review"
            return False
        confirmed = [f for f in self.torrents() if str(f.get("hash") or "") == torrent_hash and _row_has_tag(f, tag)]
        if len(confirmed) != 1:
            self._added.error = "new request tag was not confirmed; data retained for review"
            return False
        identity = {"path": chosen["name"], "index": index,
                    "size": chosen["size"], "hash": torrent_hash}
        from .retained_collection import owner_records
        prospective = owner_records(owners) + [{"client": getattr(self, "romarr_id", ""),
                        "download_id": "qbit-tag:" + tag, "selected_file": identity}]
        self._collection_owners(confirmed[0], prospective)
        self._added.selected_file = identity
        self._added.job_id = "qbit-tag:" + tag
        self._added.error = ""
        return True

    def resume_retained_collection(self, identity, owners):
        """Resume a stopped retained collection torrent and wait briefly for running state."""
        with self._selection_lock:
            torrent_hash = str(identity["hash"])
            if self._resumed_key(torrent_hash) in self.owned_torrents_provider():
                raise ValueError("torrent belongs to an active DAT source job")
            rows = [r for r in self.torrents() if r.get("hash") == identity.get("hash")]
            if len(rows) != 1:
                raise ValueError("retained collection cannot be identified")
            self._collection_owners(rows[0], owners)
            if not self.resume_torrent(torrent_hash):
                return False
            _, confirmed = self._await_resumed_row(torrent_hash)
            if not confirmed:
                self._resumed_at[self._resumed_key(torrent_hash)] = time.monotonic()
            return True

    def selective_completed(self, owners, *, ownership=None,
                            update_cache: bool = True,
                            timeout: float | None = None):
        """One completed selected member per independent request, not per torrent."""
        from .retained_collection import owner_records
        records = owner_records(owners)
        matching = [o for o in records if o["client"] == getattr(self, "romarr_id", "")]
        all_known = owner_records(ownership if ownership is not None else owners)
        selective_hashes = {o["selected_file"].get("hash") for o in all_known
                            if o["client"] == getattr(self, "romarr_id", "")}
        if update_cache:
            self._selective_hashes = selective_hashes
        if not matching:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        torrent_rows = self.torrents() if deadline is None else self.torrents(_deadline=deadline)
        rows = {str(r.get("hash") or ""): r for r in torrent_rows}
        out = []
        for torrent_hash in selective_hashes:
            if deadline is not None and time.monotonic() >= deadline:
                break
            row = rows.get(torrent_hash)
            if not row:
                continue
            try:
                files = self._collection_owners(
                    row,
                    ownership if ownership is not None else matching,
                    **({"_deadline": deadline} if deadline is not None else {}),
                )
            except requests.Timeout as exc:
                if deadline is not None:
                    break
                for owner in matching:
                    if owner["selected_file"].get("hash") == torrent_hash:
                        out.append(dict(row, tags=owner["download_id"][9:], id=owner["download_id"],
                                        _romarr_selection_error=f"Retained collection needs review: {exc}"))
                continue
            except (ValueError, KeyError, TypeError, requests.RequestException) as exc:
                for owner in matching:
                    if owner["selected_file"].get("hash") == torrent_hash:
                        out.append(dict(row, tags=owner["download_id"][9:], id=owner["download_id"],
                                        _romarr_selection_error=f"Retained collection needs review: {exc}"))
                continue
            for owner in matching:
                identity = owner["selected_file"]
                if identity.get("hash") != torrent_hash:
                    continue
                member = next((f for f in files if f.get("index") == identity.get("index")), None)
                if member and float(member.get("progress") or 0) == 1 and int(member.get("priority") or 0) > 0:
                    tag = owner["download_id"][9:]
                    out.append(dict(row, tags=tag, id=owner["download_id"]))
        return out

    def torrents(self, timeout: float | None = None, *,
                 _deadline: float | None = None) -> list[dict]:
        """Return the client's torrent list for an explicit collection plan."""
        logged_in = True
        if not self._authed:
            logged_in = self.login() if _deadline is None else self.login(_deadline=_deadline)
        if not logged_in:
            raise QbitAuthenticationError("qBittorrent authentication failed")
        get_kwargs = {"timeout": (self._deadline_timeout(_deadline, timeout)
                                  if _deadline is not None
                                  else (self._config.timeout if timeout is None else timeout))}
        if _deadline is not None:
            get_kwargs["_deadline"] = _deadline
        response = self._get("torrents/info", **get_kwargs)
        response.raise_for_status()
        return [row for row in response.json() if isinstance(row, dict)]

    def torrent_files(self, torrent_hash: str, timeout: float | None = None, *,
                      _deadline: float | None = None) -> list[dict]:
        """Return the file entries for one torrent hash."""
        logged_in = True
        if not self._authed:
            logged_in = self.login() if _deadline is None else self.login(_deadline=_deadline)
        if not logged_in:
            raise QbitAuthenticationError("qBittorrent authentication failed")
        get_kwargs = {
            "params": {"hash": torrent_hash},
            "timeout": (self._deadline_timeout(_deadline, timeout)
                        if _deadline is not None
                        else (self._config.timeout if timeout is None else timeout)),
        }
        if _deadline is not None:
            get_kwargs["_deadline"] = _deadline
        response = self._get("torrents/files", **get_kwargs)
        response.raise_for_status()
        return [row for row in response.json() if isinstance(row, dict)]

    def set_file_priorities(self, torrent_hash: str,
                            priorities: dict[int, int]) -> bool:
        """Set selected qBittorrent file priorities in compact API calls."""
        for priority in sorted(set(int(v) for v in priorities.values())):
            ids = [str(int(i)) for i, value in priorities.items()
                   if int(value) == priority]
            if not ids:
                continue
            response = self._post(
                "torrents/filePrio",
                data={"hash": torrent_hash, "id": "|".join(ids),
                      "priority": str(priority)},
                timeout=self._config.timeout,
            )
            if not response.ok:
                return False
        return True

    def delete_torrent(self, torrent_hash: str, *,
                       delete_files: bool = False) -> bool:
        """Remove only torrents unclaimed by DAT acquisition."""
        with self._selection_lock:
            blocked = set(self.owned_torrents_provider()) | {"", "all"}
            hashes = [part.strip() for part in str(torrent_hash or "").split("|")
                      if self._resumed_key(part) not in blocked]
            if not hashes:
                return False
            response = self._post(
                "torrents/delete",
                data={"hashes": "|".join(hashes),
                      "deleteFiles": "true" if delete_files else "false"},
                timeout=self._config.timeout)
            if not response.ok:
                return False
            for part in hashes:
                self._resumed_at.pop(self._resumed_key(part), None)
            return True

    def remove_download(self, download_id: str, *,
                        delete_files: bool = False) -> bool:
        """Remove a download by its ROMarr `download_id` (`qbit-tag:<tag>` or infohash).

        Used when retiring stalled/dead downloads so `romarr-*` tagged torrents
        do not accumulate indefinitely in qBittorrent (#108).
        """
        raw = str(download_id or "").strip()
        if not raw:
            return False
        if not self._authed and not self.login():
            return False
        if raw.startswith("qbit-tag:"):
            tag = raw.split(":", 1)[1].strip()
            if not tag:
                return False
            try:
                response = self._get("torrents/info", params={"tag": tag},
                                     timeout=self._config.timeout)
                rows = response.json() if response.ok else []
            except (requests.RequestException, ValueError):
                return False
            hashes = [
                str(r.get("hash") or "").strip()
                for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict) and _row_has_tag(r, tag)
                and str(r.get("hash") or "").strip()
            ]
            if not hashes:
                return False
            # A shared torrent belongs to several independent requests. Never
            # retire/delete all of their bytes through a single request tag.
            for row in rows:
                tags = {t.strip() for t in str(row.get("tags") or "").split(",") if t.strip()}
                if _row_has_tag(row, tag) and len(tags) > 1:
                    return False
            return self.delete_torrent("|".join(hashes),
                                       delete_files=delete_files)
        return self.delete_torrent(raw, delete_files=delete_files)

    def active_downloads(self) -> list[dict]:
        """All torrents visible to this client (for stall checks)."""
        return self.torrents()

    def pause_torrent(self, torrent_hash: str) -> bool:
        """Ask qBittorrent to pause or stop a torrent and clear any resume grace."""
        response = self._post("torrents/pause",
                              data={"hashes": torrent_hash},
                              timeout=self._config.timeout)
        if response.status_code == 404:
            response = self._post("torrents/stop",
                                  data={"hashes": torrent_hash},
                                  timeout=self._config.timeout)
        if not response.ok:
            return False
        for part in str(torrent_hash or "").split("|"):
            self._resumed_at.pop(self._resumed_key(part), None)
        return True

    def resume_torrent(self, torrent_hash: str) -> bool:
        """Ask qBittorrent to resume or start a torrent and record the resume timestamp."""
        response = self._post("torrents/resume",
                              data={"hashes": torrent_hash},
                              timeout=self._config.timeout)
        if response.status_code == 404:
            response = self._post("torrents/start",
                                  data={"hashes": torrent_hash},
                                  timeout=self._config.timeout)
        if response.ok:
            for part in str(torrent_hash or "").split("|"):
                key = self._resumed_key(part)
                if key:
                    self._resumed_at[key] = time.monotonic()
            return True
        return False

    def reachable(self) -> bool:
        """Whether the download client answers at all.

        Used by the status page, so a failure is reported rather than raised --
        an unreachable client is a thing to display, not an outage here.
        """
        if not self._config.base_url:
            self.detail = "no URL set"
            return False
        try:
            if not self._authed and not self.login():
                self.detail = (QBIT_API_KEY_MALFORMED if self._bad_key
                               else QBIT_LOGIN_REJECTED)
                return False
            r = self._get("app/version", timeout=self._config.timeout)
        except requests.RequestException as err:
            # The class only: exception text can carry request details.
            log.warning("qbittorrent unreachable: %s", err.__class__.__name__)
            self.detail = f"could not reach qBittorrent ({err.__class__.__name__})"
            return False
        if r.ok:
            auth = "API key" if self._has_key else (
                "signed in" if self._uses_login else "no login")
            version = (r.text or "").strip()
            valid_version = len(version) <= 32 and re.fullmatch(
                r"v?[0-9]+(?:\.[0-9]+){1,3}(?:[A-Za-z0-9.-]{1,16})?", version)
            self.detail = f"qBittorrent {version}, {auth}" if valid_version else auth
            return True
        if r.status_code in (401, 403):
            if self._has_key:
                log.warning("qbittorrent rejected the API key (status %s)", r.status_code)
                self.detail = QBIT_API_KEY_REJECTED.format(status=r.status_code)
            elif self._uses_login:
                self.detail = QBIT_LOGIN_REJECTED
            else:
                self.detail = ("qBittorrent requires a login: set a username and "
                               "password, or an API key (qBittorrent 5.2+)")
        else:
            self.detail = f"qBittorrent answered HTTP {r.status_code}"
        return False

    def completed(self, *, repair=True, timeout: float | None = None) -> list[dict]:
        """Torrents in our category that have finished.

        A torrent qBittorrent emptied is repaired and withheld rather than
        offered to the importer: it reports as finished with nothing on disk,
        so passing it on produces an import of a file that was never fetched.
        """
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        if not self._authed:
            if deadline is None:
                self.login()
            else:
                self.login(_deadline=deadline)
        get_kwargs = {
            "params": {"category": self._config.category, "filter": "completed"},
            "timeout": (self._deadline_timeout(deadline)
                        if deadline is not None
                        else self._config.timeout),
        }
        if deadline is not None:
            get_kwargs["_deadline"] = deadline
        response = self._get("torrents/info", **get_kwargs)
        response.raise_for_status()
        done = []
        for row in response.json():
            if _deselected(row):
                if (row.get("hash") in self._selective_hashes or "romarr-collection-" in str(row.get("tags") or "")):
                    continue
                if repair:
                    self.reselect(row)
            else:
                done.append(row)
        return done

    def _read_progress(self, *, deadline: float | None = None, rich: bool = False) -> dict[str, dict]:
        import math
        if deadline is None:
            deadline = time.monotonic() + 2
        if not self._authed and not self.login(_deadline=deadline):
            if rich:
                raise RuntimeError("qBittorrent authentication failed")
            return {}
        response = self._get("torrents/info", params={"category": self._config.category},
                             _deadline=deadline, timeout=2)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            if rich:
                raise RuntimeError("qBittorrent returned an unexpected response")
            return {}
        out = {}
        for row in payload[:10000]:
            if not isinstance(row, dict):
                continue
            key = str(row.get("hash") or "").lower()
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", key):
                continue
            try:
                percent = float(row.get("progress") or 0)
                eta = float(row.get("eta", -1))
                speed = float(row.get("dlspeed") or 0)
                if not all(math.isfinite(v) for v in (percent, eta, speed)):
                    continue
            except (ValueError, TypeError, OverflowError):
                continue
            item = {
                "tags": [t.strip() for t in str(row.get("tags") or "").split(",") if t.strip()],
                "progress": round(max(0, min(1, percent)) * 100, 1),
                "eta": int(eta) if 0 <= eta < 8640000 else None,
                "speed": max(0, int(speed)),
                "dl_state": str(row.get("state") or "")[:80],
            }
            if rich:
                total = int(row.get("size") or row.get("total_size") or 0)
                done = int(row.get("completed") or row.get("downloaded") or 0)
                item["name"] = str(row.get("name") or "")[:240]
                item["hash"] = key
                item["size"] = total if total > 0 else None
                item["downloaded"] = done if done >= 0 and total > 0 else None
            out[key] = item
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read category-scoped progress, without changing torrent state."""
        return self._read_progress(deadline=deadline, rich=False)

    def monitor_jobs(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Rich read-only category-scoped progress (with name & byte sizes) for the dashboard monitor."""
        return self._read_progress(deadline=deadline, rich=True)

    def reselect(self, row: dict) -> bool:
        """Set every file in one torrent back to normal priority.

        qBittorrent runs its own "Excluded file names" filter as a torrent is
        added and marks each match "do not download". The lists people paste
        into it come from the video side of the *arr world and name every
        archive and disc image -- `*.zip`, `*.7z`, `*.rar`, `*.iso`, `*.bin`,
        `*.cue` -- which is junk around a film and is the entire payload here.
        A ROM torrent can lose every one of its files to it, and then reports
        `amount_left = 0` and sits in a seeding state at 0%: complete, to
        anyone reading the client, and never going to fetch a byte.

        There is no add-time flag to opt out of that filter, so the only way
        back is to undo it afterwards. Done from this poll rather than from
        `add` because a magnet has no file list until its metadata arrives,
        which is minutes after the add call has returned.

        Only a torrent with *nothing* selected is touched. A part-selected one
        is somebody's deliberate choice and is left alone.
        """
        with self._selection_lock:
            if self._resumed_key(row.get("hash")) in self.owned_torrents_provider():
                return False
            return self._reselect(row)

    def _reselect(self, row: dict) -> bool:
        """Repair an unowned torrent while holding the selection lock."""
        files = self._get("torrents/files",
                          params={"hash": row.get("hash", "")},
                          timeout=self._config.timeout)
        if not files.ok:
            return False
        listing = files.json()
        if not listing or any(f.get("priority", 1) for f in listing):
            return False
        # `index` arrives with the file on any qBittorrent worth talking to,
        # but it was added mid-life to the API and position is what it means.
        ids = "|".join(str(f.get("index", i)) for i, f in enumerate(listing))
        response = self._post(
            "torrents/filePrio",
            data={"hash": row.get("hash", ""), "id": ids, "priority": 1},
            timeout=self._config.timeout,
        )
        if not response.ok:
            log.warning("qbittorrent refused to re-select %s: %s",
                        row.get("name", ""), response.status_code)
            return False
        log.info("re-selected %d file(s) qbittorrent had excluded from %s",
                 len(listing), row.get("name", ""))
        return True


# ---------------------------------------------------------------------- RomM --

@dataclass(frozen=True)
class RommConfig:
    base_url: str
    username: str = ""
    password: str = ""
    api_token: str = ""
    timeout: int = 30
    read_only: bool = False


class Romm:
    """Authenticates and asks RomM to rescan after an import.

    One of several libraries ROMarr can drive -- see libraries.py for the
    protocol every backend implements.
    """

    # Shown in the UI so it is obvious which library is attached.
    name = "RomM"

    # Only what a rescan needs. Asking for more than that on a service account
    # is how an integration quietly becomes a way to delete someone's library.
    SCOPES = "roms.read platforms.read collections.read"

    #: The same, plus permission to run the rescan task. Requested FIRST and
    #: fallen back from, because the two RomM versions disagree in opposite
    #: directions and a single answer breaks one of them:
    #:
    #:   * RomM 5.x enforces scopes, so without `tasks.run` every rescan is
    #:     a bare 403 that reads as an account-permission problem.
    #:   * RomM 4.x refuses to ISSUE a token carrying a scope the account
    #:     does not hold -- so demanding it unconditionally 403s the login
    #:     itself and takes the whole library down with it. Proven against a
    #:     live 4.x install, where this exact change broke everything.
    #:
    #: Asking for the better token and quietly accepting the lesser one is
    #: the only shape that serves both.
    SCOPES_WITH_TASKS = ("roms.read platforms.read collections.read "
                         "tasks.run")

    # Health and badge calls get their own short budget; see count().
    HEALTH_TIMEOUT = 5

    # The three `limit=1` queries behind counts(). Each returns a total and no
    # rows, but the `missing` filter is the slow part on a large library: a
    # 28k-game RomM measured 6-8 s warm and 9.6 s with a cold MariaDB buffer
    # pool (issue #216), so the 5 s health budget hung up on a healthy server.
    COUNT_TIMEOUT = 60

    # RomM sorts by name using a natural-sort expression -- nested
    # REGEXP_REPLACE over roms.name. Being computed, no index can serve it, so
    # the database evaluates it for every row and then filesorts; LIMIT cannot
    # help because the sort happens first. On a 72,000-row library that is a
    # sixty-second query.
    #
    # Sorting by the primary key instead is free, and the alphabetical order it
    # gives up means nothing here: this feeds a count and a poster grid, not a
    # browsable index. The two aggregate extras are likewise work nobody here
    # consumes.
    CHEAP_QUERY = {
        "order_by": "id",
        "with_char_index": "false",
        "with_filter_values": "false",
    }

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def __init__(self, config: RommConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        #: RomM 4.x calls the scan task `scan`; 5.x calls it `scan_library`.
        #: Corrected on first use from the server's own error body, then
        #: remembered, so the version difference costs one extra request
        #: per process rather than a broken rescan.
        self._scan_task = "scan"
        #: Whether this server has RomM 5.4's dedicated `POST /api/tasks/scan`.
        #: None until the first rescan finds out; False once it answered 404 or
        #: 405, so older servers pay for the probe once rather than per import.
        self._scan_endpoint: bool | None = None
        #: Platform folders whose rescan RomM refused with 409 because another
        #: scan was already running or queued. RomM 5.4 allows one library
        #: scan at a time whatever platforms it covers, so a batch import
        #: across platforms would otherwise rescan only the first one. None in
        #: the set stands for the whole library. Folded into the next scan
        #: request, and retried on a timer so the last import is not left
        #: waiting for RomM's nightly scan.
        self._deferred_scan: set[str | None] = set()
        self._deferred_lock = threading.Lock()
        self._deferred_timer: threading.Timer | None = None
        self._deferred_attempts = 0
        #: How the retry is scheduled; tests replace it to run it by hand.
        self._timer = threading.Timer
        self._token = config.api_token or ""
        #: Whether `_token` came from the password grant, as opposed to being
        #: configured. Only a token ROMarr itself obtained can be replaced.
        self._token_from_login = False

    #: Refresh a password-grant token this many seconds before its `exp`.
    REFRESH_MARGIN = 60

    @staticmethod
    def _jwt_expiry(token: str) -> float | None:
        """The `exp` claim of a JWT, read without verifying it, or None.

        Only used to decide when to ask for a new token, never to trust one.
        Opaque tokens (`rmm_...` client tokens) and anything unparseable give
        None and are simply used until the server says otherwise.
        """
        try:
            payload = token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
            return float(exp) if isinstance(exp, (int, float)) else None
        except (IndexError, ValueError, TypeError, AttributeError):
            return None

    def token(self) -> str | None:
        if self._token and self._token_from_login:
            expiry = self._jwt_expiry(self._token)
            if expiry is not None and expiry - time.time() < self.REFRESH_MARGIN:
                # About to lapse. Swap it now rather than let RomM answer the
                # next request with its 500 for a dead bearer token.
                stale, self._token = self._token, ""
                if self.token():
                    return self._token
                self._token = stale
                return stale
        if self._token:
            return self._token
        if not (self._config.username and self._config.password):
            return None
        response = None
        scopes = (self.SCOPES,) if self._config.read_only else (self.SCOPES_WITH_TASKS, self.SCOPES)
        for scope in scopes:
            response = self._session.post(
                f"{self._config.base_url.rstrip('/')}/api/token",
                data={
                    "grant_type": "password",
                    "username": self._config.username,
                    "password": self._config.password,
                    "scope": scope,
                },
                timeout=self._config.timeout,
            )
            if response.ok:
                if scope is self.SCOPES and not self._config.read_only:
                    log.info("romm issued a read-only token: this account "
                             "cannot run tasks, so imports will not trigger "
                             "a rescan and RomM picks them up on its own "
                             "schedule instead")
                break
        if response is None or not response.ok:
            # Never echo the body: a failed auth response can repeat the
            # submitted credentials back at you.
            log.warning("romm auth failed with status %s",
                        getattr(response, "status_code", "no response"))
            return None
        self._token = response.json().get("access_token", "")
        self._token_from_login = bool(self._token)
        return self._token or None

    WRITE_SCOPES = "roms.read roms.write"

    def write_token(self, refresh: bool = False) -> str | None:
        """A bearer token that may edit ROMs, for soundtrack uploads and undo.

        An operator-configured API token is used as it is (RomM decides what it
        may do). Otherwise this is a second password grant with the write scope,
        cached apart from the read-only token and renewed shortly before it
        expires. Returns None when there is nothing to sign in with, or RomM
        refuses; the body of a refusal is never logged.
        """
        if self._config.api_token:
            return self._config.api_token
        cached = getattr(self, "_write_token", "")
        if cached and not refresh:
            expiry = self._jwt_expiry(cached)
            if expiry is None or expiry - time.time() >= self.REFRESH_MARGIN:
                return cached
        if not (self._config.username and self._config.password):
            return None
        response = self._session.post(
            f"{self._config.base_url.rstrip('/')}/api/token",
            data={"grant_type": "password", "username": self._config.username,
                  "password": self._config.password, "scope": self.WRITE_SCOPES},
            timeout=self._config.timeout, allow_redirects=False)
        if not response.ok:
            log.warning("romm write auth failed with status %s", response.status_code)
            self._write_token = ""
            return None
        self._write_token = response.json().get("access_token", "")
        return self._write_token or None


    #: For save sync: read and upload the account's own saves and states.
    #: A separate grant from the library token, so switching save sync on
    #: never widens what every other call can do.
    ASSET_SCOPES = "roms.read assets.read assets.write"

    def assets_token(self, refresh: bool = False) -> str | None:
        """A bearer token that may read and upload this account's saves and states.

        An operator-configured API token is used as it is. Otherwise this is a
        password grant with the asset scopes, cached and renewed shortly before
        it expires. Returns None when RomM refuses; the body of a refusal is
        never logged.
        """
        if self._config.api_token:
            return self._config.api_token
        cached = getattr(self, "_assets_token", "")
        if cached and not refresh:
            expiry = self._jwt_expiry(cached)
            if expiry is None or expiry - time.time() >= self.REFRESH_MARGIN:
                return cached
        if not (self._config.username and self._config.password):
            return None
        response = self._session.post(
            f"{self._config.base_url.rstrip('/')}/api/token",
            data={"grant_type": "password", "username": self._config.username,
                  "password": self._config.password, "scope": self.ASSET_SCOPES},
            timeout=self._config.timeout, allow_redirects=False)
        if not response.ok:
            log.warning("romm save-sync auth failed with status %s", response.status_code)
            self._assets_token = ""
            return None
        self._assets_token = response.json().get("access_token", "")
        return self._assets_token or None

    def _token_refused_with_500(self) -> bool:
        """Whether a 500 is RomM 5.3.1 rejecting our expired bearer token.

        RomM 5.3.1 lets `OAuthCredentialsException` escape its auth middleware
        (rommapp/romm#4788), so an expired or invalid JWT gets a bare
        "Internal Server Error" from EVERY endpoint, `/api/heartbeat` included,
        and nothing in the body names the cause. A body match is therefore not
        possible; behaviour is. The heartbeat answers 200 with no token and
        500 with ours only when the token is the problem. A server that is
        down fails the first probe, so a real outage is never read as auth.
        """
        if not (self._token and self._token_from_login
                and self._config.username and self._config.password):
            return False
        url = f"{self._config.base_url.rstrip('/')}/api/heartbeat"
        try:
            bare = self._session.get(url, timeout=self.HEALTH_TIMEOUT)
            if not bare.ok:
                return False
            with_token = self._session.get(
                url, headers={"Authorization": f"Bearer {self._token}"},
                timeout=self.HEALTH_TIMEOUT)
        except requests.RequestException:
            return False
        return with_token.status_code == 500

    def _headers(self) -> dict[str, str]:
        token = self.token()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _get(self, url: str, params: dict, timeout: int):
        """GET with one re-authentication if the token has expired.

        RomM's access token is short-lived -- about ten minutes. It was fetched
        once and cached for the life of the process, so every call after that
        expiry returned 401 forever: the library refreshed correctly at startup
        and then failed identically for as long as the service stayed up. A
        restart appeared to fix it, which made it look like a slow leak rather
        than an expired credential.

        A 401 is retried, and so is a 500 that `_token_refused_with_500` can
        attribute to the token (RomM 5.3.1 reports a dead bearer token that
        way). Each request is retried at most once. A 403 is a permissions
        problem that another token will not solve, and retrying it would just
        double the load while producing the same answer.
        """
        response = self._session.get(url, params=params, headers=self._headers(),
                                     timeout=timeout)
        if response.status_code == 401 or (
                response.status_code == 500 and self._token_refused_with_500()):
            log.info("romm token rejected; re-authenticating")
            self._token = ""
            response = self._session.get(url, params=params,
                                         headers=self._headers(), timeout=timeout)
        return response

    #: What RomM keeps against a ROM entry that would go with it if deleted.
    ATTACHMENTS = ("all_user_saves", "all_user_states", "all_user_screenshots", "all_user_notes",
                   "user_collections")

    def rom_attachments(self, rom_id: str) -> dict | None:
        """Whether one ROM entry is missing from disk, and what is attached to it.

        `{"missing": bool, "attached": {name: count}}`, counting only kinds
        with something in them; None when RomM cannot be read or answers
        something else.
        """
        try:
            response = self._get(f"{self._config.base_url.rstrip('/')}/api/roms/{int(rom_id)}", {},
                                 self._config.timeout)
            if not response.ok:
                return None
            row = response.json()
        except (requests.RequestException, ValueError, TypeError):
            return None
        if not isinstance(row, dict) or str(row.get("id")) != str(int(rom_id)):
            return None
        attached = {}
        for name in self.ATTACHMENTS:
            if name not in row:
                return None          # absent attachment field (e.g. older RomM) keeps the entry
            value = row[name]
            if not isinstance(value, list):
                return None          # None or non-list keeps the entry
            if value:
                attached[name.replace("all_user_", "").replace("user_", "")] = len(value)
        return {"missing": bool(row.get("missing_from_fs")), "attached": attached}

    def delete_rom_entry(self, rom_id: str) -> bool:
        """Delete one ROM entry from RomM's database, never its file. Needs `roms.write`."""
        try:
            token = self.write_token()
            if not token:
                return False
            response = self._session.post(
                f"{self._config.base_url.rstrip('/')}/api/roms/delete",
                json={"roms": [int(rom_id)], "delete_from_fs": []},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._config.timeout, allow_redirects=False)
            if not response.ok:
                log.warning("romm refused to delete a ROM entry with status %s", response.status_code)
                return False
            return int((response.json() or {}).get("successful_items") or 0) == 1
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            return False

    def reachable(self) -> bool:
        """Whether RomM answers, on the health budget rather than the full one.

        This feeds a status page. A dependency that is merely slow must not
        hold the page open for the whole request timeout -- that turns "RomM is
        struggling" into "ROMarr is broken", which is the wrong diagnosis to
        hand somebody.

        The heartbeat is deliberately unauthenticated here: fetching a token
        first would make this as slow as whatever is wrong with the API, which
        is exactly what it is trying to report on.
        """
        try:
            response = self._session.get(
                f"{self._config.base_url.rstrip('/')}/api/heartbeat",
                timeout=self.HEALTH_TIMEOUT,
            )
            return response.ok
        except requests.RequestException as err:
            log.warning("romm unreachable: %s", err.__class__.__name__)
            return False

    def server_version(self) -> str:
        """The RomM version the heartbeat reports, or "" when it cannot say.

        Unauthenticated and on the health budget, like `reachable`: the health
        page compares it with the RomM releases ROMarr was tested against
        (romarr/romm_compat.json), and that comparison must never stall it.
        """
        try:
            response = self._session.get(
                f"{self._config.base_url.rstrip('/')}/api/heartbeat",
                timeout=self.HEALTH_TIMEOUT,
            )
            data = response.json() if response.ok else {}
        except (requests.RequestException, ValueError):
            return ""
        system = data.get("SYSTEM") if isinstance(data, dict) else None
        found = system.get("VERSION") if isinstance(system, dict) else None
        return str(found or "")

    def count(self) -> int:
        """How many ROMs RomM has, without fetching any of them.

        The nav badge only needs the number. Asking for 500 full records to
        call len() on them took thirty seconds against a real library and
        stalled every page that showed the badge -- which looked like RomM
        being down rather than a query being wrong.
        """
        url = f"{self._config.base_url.rstrip('/')}/api/roms"
        # A short, separate budget on purpose. This feeds a nav badge, and a
        # slow library endpoint must degrade to "unknown" rather than holding
        # a page open for the full request timeout -- which reads as the whole
        # application being broken when only one count is unavailable.
        response = self._get(url, {"limit": 1, **self.CHEAP_QUERY},
                             self.HEALTH_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict):
            return int(payload.get("total") or len(payload.get("items") or []))
        return len(payload)

    def fingerprint(self) -> tuple:
        """A cheap change signal: the total, the newest edit and the newest row.

        Two `limit=1` queries, about a second each against a 76k library, in
        place of the minutes-long walk they let the background reader skip. A
        RomM scan, re-match or import moves `updated_at`; a new row moves the
        highest id; a deletion moves the total.
        """
        url = f"{self._config.base_url.rstrip('/')}/api/roms"
        marks = []
        for order in ("updated_at", "id"):
            response = self._get(url, {"limit": 1, **self.CHEAP_QUERY,
                                       "order_by": order, "order_dir": "desc"},
                                 self.HEALTH_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            items = (payload.get("items") or []) if isinstance(payload, dict) else payload
            top = items[0] if items and isinstance(items[0], dict) else {}
            total = payload.get("total") if isinstance(payload, dict) else len(items)
            marks.append((total, top.get("id"), top.get("updated_at")))
        return tuple(marks)

    def counts(self) -> dict:
        """The three numbers a library has, not the one it usually reports.

        `count()` answers with everything RomM holds a row for, and on a
        library that catalogues streamed entries that sum is misleading in a
        specific way: measured against romm.moveweight.com it is 166,548, of
        which 72,120 are files on disk and 94,428 are rows for things that
        live somewhere else. Presenting the sum as "games in library" makes a
        collection look twice its size and buries the only question worth
        asking about a catalogued entry, which is whether it is here yet.

        RomM 5.x answers this without a walk -- `missing` is a server-side
        filter, so each number is a `limit=1` query that returns a `total` and
        no rows. They run on COUNT_TIMEOUT, not the health budget: the filtered
        queries are the slow ones on a large library (issue #216).
        """
        url = f"{self._config.base_url.rstrip('/')}/api/roms"

        def ask(**extra) -> int:
            response = self._get(url, {"limit": 1, **self.CHEAP_QUERY, **extra},
                                 self.COUNT_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict):
                return int(payload.get("total")
                           or len(payload.get("items") or []))
            return len(payload)

        total = ask()
        on_disk = ask(missing="false")
        catalogued = ask(missing="true")
        if on_disk + catalogued != total:
            # RomM 4.x has no `missing` filter, and FastAPI ignores query
            # parameters a route does not declare -- so both "filtered" calls
            # come back with the whole library and the split reads as
            # "everything is on disk, and also everything is catalogued".
            # The sum is the tell. When it does not reconcile the split is
            # reported as unknown, because a wrong breakdown on this page is
            # worse than no breakdown: it is the thing being fixed.
            log.info("romm did not honour the `missing` filter (%d + %d != %d); "
                     "reporting the library total without a split",
                     on_disk, catalogued, total)
            return {"total": total, "on_disk": None, "catalogued": None}
        return {"total": total, "on_disk": on_disk, "catalogued": catalogued}

    # The background fetch gets a long budget on purpose. Nothing waits on it,
    # and RomM's library query takes around three minutes on a large, contended
    # library -- so a thirty-second budget could never have succeeded, which is
    # why the shelf stayed empty no matter how often it retried.
    #
    # Shared with the other backends rather than owned here: the service reads
    # this off whichever library is attached, so it is part of the protocol.
    BACKGROUND_TIMEOUT = DEFAULT_BACKGROUND_TIMEOUT

    def _fetch_platforms(self) -> list[dict]:
        """Fetch raw platform records from RomM's `/api/platforms` endpoint."""
        url = f"{self._config.base_url.rstrip('/')}/api/platforms"
        response = self._get(url, {}, self.HEALTH_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        rows = payload if isinstance(payload, list) else payload.get("items", [])
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            out.append({
                "platform": str(row.get("display_name") or row.get("name")
                                or row.get("slug") or ""),
                "slug": str(row.get("slug") or ""),
                "fs_slug": str(row.get("fs_slug") or ""),
                "count": int(row.get("rom_count") or 0),
            })
        return out

    def platforms(self) -> list[dict]:
        """Every populated platform and its rom count, in one fast call.

        The shelf's platform chips used to be derived from whatever rows the
        background walk had cached so far, which meant a 166,578-game
        library showed eight platforms for the first several minutes and
        grew them one at a time -- a person looking for PC or Xbox
        concluded they were not supported.

        RomM knows all of this instantly and exactly. Asking it is one
        request against an endpoint with no rows in it, and the answer is
        the whole truth rather than a prefix of it.
        """
        # Platforms RomM defines but holds nothing for are noise: it
        # ships 393 of them and this library has content in 84.
        out = [row for row in self._fetch_platforms() if row["count"] > 0]
        return sorted(out, key=lambda p: (-p["count"], p["platform"]))

    def platform_bindings(self) -> list[dict]:
        """Return every RomM platform binding, including empty platforms.

        Used to detect folder-name mismatches against ROMarr's configured
        `platform_folders` before imports create duplicate platforms in RomM.
        """
        return [row for row in self._fetch_platforms() if row["slug"]]

    def friend_page(self, *, limit: int, offset: int = 0, q: str = "",
                    platform: str = "") -> dict:
        """Read one page of games a RomM account can see, including unhashed games."""
        base = self._config.base_url.rstrip("/")
        reply = self._get(base + "/api/platforms", {}, self._config.timeout)
        reply.raise_for_status()
        payload = reply.json()
        platforms = self._friend_rows(payload)
        ids = {str(row["slug"]): row["id"] for row in platforms
               if isinstance(row, dict) and row.get("slug") and row.get("id")}
        params = {"limit": limit, "offset": offset, "with_total": "true",
                  **self.CHEAP_QUERY}
        if q:
            params["search_term"] = q
        if platform:
            if platform not in ids:
                return {"items": [], "total": 0, "platforms": sorted(ids)}
            params["platform_ids"] = ids[platform]
        reply = self._get(base + "/api/roms", params, self._config.timeout)
        reply.raise_for_status()
        payload = reply.json()
        rows = self._friend_rows(payload)
        total = payload.get("total") if isinstance(payload, dict) else None
        if total is None:
            total = offset + len(rows) + int(len(rows) >= limit)
        if type(total) is not int or total < 0:
            raise ValueError("RomM returned an invalid game count")
        items = [self._friend_rom(row) for row in rows
                 if isinstance(row, dict) and re.fullmatch(r"[0-9]{1,18}", str(row.get("id") or ""))]
        return {"items": items, "total": total, "platforms": sorted(ids)}

    @staticmethod
    def _friend_rows(payload) -> list:
        """Validate a RomM list or paginated response before inspecting its rows."""
        rows = payload.get("items") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ValueError("RomM did not return a list of items")
        return rows

    @staticmethod
    def _friend_rom(row: dict) -> dict:
        """Return the game identity and the file information needed for an import."""
        filename = str(row.get("fs_name") or "")
        download = bool(filename and "/" not in filename and chr(92) not in filename
                        and filename not in (".", "..")
                        and not row.get("missing_from_fs") and not row.get("is_multi"))
        sha1 = str(row.get("sha1_hash") or "").strip().lower()
        return {"rom_id": str(row["id"]), "title": str(row.get("name") or filename),
                "platform": str(row.get("platform_slug") or ""), "filename": filename,
                "sha1": sha1 if re.fullmatch(r"[a-f0-9]{40}", sha1) else "",
                "verified": False, "downloadable": download}

    def friend_rom(self, rom_id: str, *, title: str = "", platform: str = "") -> dict:
        """Resolve the exact ID through this account's detail or catalogue view."""
        if not rom_id.isascii() or not rom_id.isdecimal() or len(rom_id) > 18:
            raise ValueError("a numeric RomM game ID is required")
        base = self._config.base_url.rstrip("/")
        reply = self._get(base + "/api/roms/" + rom_id, {}, self._config.timeout)
        if reply.status_code >= 500 and title:
            # Some RomM instances fail while expanding per-game metadata.
            # Search hints narrow the request. Only the exact ID from the
            # same authenticated catalogue may supply file metadata.
            page = self.friend_page(limit=100, q=title[:300], platform=platform)
            match = next((row for row in page["items"] if row["rom_id"] == rom_id), None)
            if match is not None:
                return match
        reply.raise_for_status()
        row = reply.json()
        if not isinstance(row, dict) or str(row.get("id")) != rom_id:
            raise ValueError("RomM did not return the requested game")
        return self._friend_rom(row)

    def hashes(self, limit: int = 500, offset: int = 0,
               timeout: int | None = None) -> tuple[list[dict], int]:
        """One page of `{sha1, name, platform, verified}` straight from RomM.

        Returns `(rows, seen)`, and the second number is load-bearing: most
        of a large RomM is entries with no hash at all -- catalogued cloud
        titles that were never scanned off a disk. Filtering those out makes
        a full page look short, so a caller that paginates on `len(rows)`
        stops after the first page. That is not hypothetical: it read 491
        dumps out of 166,578 and reported success.

        RomM stores `sha1_hash`, `md5_hash` and `crc_hash` against every rom
        and serves them on the normal listing, which means netplay does not
        need ROMarr to have walked and hashed the library itself. That matters
        twice over: it makes matching work on a library too large to audit in
        an evening, and it is what lets ROMarr agree on bytes with somebody
        running a plain RomM that has never heard of this protocol.

        `verified` is deliberately False. A hash from RomM says what the file
        is, not that anybody checked it against No-Intro or Redump -- that
        remains ROMarr's own claim to make, and overstating it here would put
        a "verified" badge on a shelf nobody verified.
        """
        url = f"{self._config.base_url.rstrip('/')}/api/roms"
        response = self._get(url, {"limit": limit, "offset": offset},
                             timeout or self._config.timeout)
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items",
                            payload if isinstance(payload, list) else [])
        out = []
        for it in items:
            if not isinstance(it, dict):
                continue
            sha1 = str(it.get("sha1_hash") or "").strip().lower()
            if not sha1:
                # Unidentified or still scanning. Skipped rather than
                # guessed at: a netplay match on a missing hash is the
                # failure this whole mechanism exists to prevent.
                continue
            filename = str(it.get("fs_name") or "")
            folder = PurePosixPath(str(it.get("fs_path") or "").replace("\\", "/"))
            parts = folder.parts
            if parts[:1] == ("roms",):
                parts = parts[1:]
            path = filename
            if not folder.is_absolute() and ".." not in parts and parts:
                path = PurePosixPath(*parts, filename).as_posix() if filename else ""
            out.append({
                "sha1": sha1,
                "name": it.get("name") or it.get("fs_name_no_tags")
                        or it.get("fs_name") or "",
                "platform": it.get("platform_slug") or "",
                "verified": False,
                "path": path,
            })
        return out, len(items)

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[dict]:
        """The library, flattened to what a poster grid needs.

        RomM's rom payload is large and mostly irrelevant here; sending all of
        it to a browser to render a name and a cover is wasteful, so it is
        reduced server-side.

        `summary` and `merged_screenshots` are on the payload and stay there.
        The whole result is held in memory for the shelf, and a 400-character
        blurb per row is 60MB on a 166k library to decorate a tile -- worth
        fetching for one game on demand, not for all of them up front.
        """
        url = f"{self._config.base_url.rstrip('/')}/api/roms"
        try:
            response = self._get(
                url, {"limit": limit, "offset": offset, **self.CHEAP_QUERY},
                timeout or self._config.timeout)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as err:
            log.warning("romm library read failed: %s", err)
            raise

        items = payload.get("items", payload if isinstance(payload, list) else [])
        base = self._config.base_url.rstrip("/")
        out = []
        for it in items:
            if not isinstance(it, dict):
                continue
            cover = it.get("path_cover_small") or it.get("path_cover_large") or ""
            if cover and not cover.startswith("http"):
                cover = f"{base}/{cover.lstrip('/')}"
            if cover.startswith("http://"):
                # A plain-http library behind an https proxy is the common
                # self-hosted shape, and a browser will not render an http
                # image on an https page -- mixed content, silently blank
                # posters. Route it through ROMarr's own origin instead: the
                # browser fetches same-origin (whatever scheme the UI is
                # served over), ROMarr fetches the library server-side where
                # the internal address is reachable and mixed content is not
                # a thing. https covers stay direct -- no proxy needed, and
                # no bytes through ROMarr that do not have to be.
                from urllib.parse import quote
                cover = "/api/v1/asset?url=" + quote(cover, safe="")
            # RomM keeps what it learned from IGDB and friends in `metadatum`,
            # merged across whichever providers identified the game. Absent
            # for anything unidentified, which is most of a fresh library --
            # so every read is defensive and an empty result is normal.
            meta = it.get("metadatum") if isinstance(it.get("metadatum"), dict) else {}
            genres = _vocabulary(meta.get("genres"))
            regions = _vocabulary(it.get("regions"))
            languages = it.get("languages")
            size_bytes = it.get("fs_size_bytes")
            # The whole date, and the year derived from it rather than read
            # separately -- two parses of the same field are two chances to
            # disagree about what year a game came out in.
            released = _release_date(meta.get("first_release_date"))
            year = int(released[:4]) if released else 0
            try:
                rating = float(meta.get("average_rating") or 0)
            except (TypeError, ValueError):
                rating = 0.0
            # RomM's average_rating is a percentage: measured across this
            # library it runs 15.0 to 100.0 and never lands in 0-10. ROMarr
            # shows it as "★9.6" and Discover called anything over 7.5 a
            # hidden gem, so every rated game was a hidden gem and every
            # poster claimed a score of 63.9 out of 10. Scaled here, at the
            # one place that knows the provider, rather than at each of the
            # readers. The guard leaves an already-0-10 value alone in case
            # an older RomM stores it that way.
            rating = round(rating / 10 if rating > 10 else rating, 1)

            # Local or catalogued-elsewhere, from RomM's own bookkeeping.
            # `missing_from_fs` means the row exists in the database and the
            # bytes do not exist on disk -- which is precisely what a
            # plugin-catalogued Archive.org or Flashpoint entry looks like.
            # On a large install this is the majority of the shelf and the
            # single most useful axis there is: "plays right now" versus
            # "would have to be fetched first".
            origin = "cloud" if it.get("missing_from_fs") else "local"
            # And, for the catalogued half, WHICH catalogue. Read off the
            # filename rather than the display name: the evidence lives in
            # `fs_name` -- RomM copies it into `name` for anything no
            # provider identified, which is all of them here, but a future
            # metadata scan would rename them and take the evidence with it.
            provenance = classify_provenance(
                str(it.get("fs_name") or it.get("name") or ""), origin)
            # Which player can open this row. RomM publishes `fs_extension`
            # dotless (`swf`, `chd`), and it is present on catalogued rows too
            # -- the row knows what the file would be even when the file is
            # not here, which is what makes "Ruffle would play this once
            # ROMarr fetches it" a sentence ROMarr can say.
            extension = str(it.get("fs_extension") or "").strip().lower()
            if extension and not extension.startswith("."):
                extension = f".{extension}"
            out.append(Game(
                id=str(it.get("id") or ""),
                name=str(it.get("name") or it.get("fs_name") or "Unknown"),
                platform=str(it.get("platform_display_name")
                             or it.get("platform_slug") or ""),
                cover=cover,
                genres=genres,
                regions=regions,
                year=year,
                rating=rating,
                released=released,
                # RomM timestamps every row it holds, whether or not any
                # provider ever identified the game. That makes these the
                # only dates a ROM library reliably has: sampled across the
                # library this was measured against, between a third and
                # three quarters of rows carry a release date depending on
                # where you look, and every one of them carries these two.
                added=str(it.get("created_at") or "")[:10],
                updated=str(it.get("updated_at") or "")[:10],
                franchises=_vocabulary(meta.get("franchises")),
                companies=_vocabulary(meta.get("companies")),
                modes=_vocabulary(meta.get("game_modes")),
                players=str(meta.get("player_count") or ""),
                origin=origin,
                provenance=provenance,
                extension=extension,
                platform_slug=str(it.get("platform_slug") or ""),
                file_name=str(it.get("fs_name") or ""),
                languages=_vocabulary(languages) if isinstance(languages, list) else (),
                size_bytes=size_bytes if type(size_bytes) is int and size_bytes >= 0 else None,
            ))
        return out

    #: How long to wait before asking again after a 409, and how many times.
    #: A quick scan of one platform takes seconds to minutes; a scheduled
    #: full scan can take much longer, after which the nightly scan is the
    #: fallback anyway.
    DEFERRED_SCAN_SECONDS = 120
    DEFERRED_SCAN_ATTEMPTS = 30

    def _defer_scan(self, wanted: set[str | None]) -> None:
        """Remember platforms RomM was too busy to scan, and retry later."""
        with self._deferred_lock:
            self._deferred_scan |= wanted
            if self._deferred_timer is not None:
                return
            if self._deferred_attempts >= self.DEFERRED_SCAN_ATTEMPTS:
                log.warning(
                    "romm is still scanning after %d retries; leaving %s to "
                    "its next scheduled scan",
                    self._deferred_attempts,
                    ", ".join(sorted(s or "the library" for s in self._deferred_scan)))
                self._deferred_scan.clear()
                self._deferred_attempts = 0
                return
            self._deferred_attempts += 1
            log.info("romm is already scanning; rescanning %s in %ds",
                     ", ".join(sorted(s or "the library" for s in self._deferred_scan)),
                     self.DEFERRED_SCAN_SECONDS)
            timer = self._timer(self.DEFERRED_SCAN_SECONDS, self._retry_deferred_scan)
            timer.daemon = True
            self._deferred_timer = timer
        timer.start()

    def _retry_deferred_scan(self) -> None:
        with self._deferred_lock:
            self._deferred_timer = None
            if not self._deferred_scan:
                return
            # rescan() folds the rest of the set back in.
            slug = self._deferred_scan.pop()
        try:
            ok = self.rescan(fs_slug=slug) if slug is not None else self.rescan()
        except Exception as err:  # a timer thread has no caller to raise to
            log.warning("romm deferred rescan failed: %s", err)
            ok = False
        if not ok:
            # rescan() keeps the platforms it was carrying for others, but not
            # the one it was asked for; this one was deferred too.
            with self._deferred_lock:
                self._deferred_scan.add(slug)

    def rescan(self, platform_slug: str | None = None, *,
               fs_slug: str | None = None) -> bool:
        """Ask RomM to pick up newly-imported files.

        Optional by design. The import has already put the ROM in the library
        directory by the time this runs, so RomM finds it on its next scheduled
        scan regardless -- this only makes it immediate. A failure here is
        logged and reported, never raised, because a successful import must not
        be reported as a failure over a courtesy call.

        When `fs_slug` is provided (from `platform_folders`), it is sent verbatim
        as RomM's folder identifier rather than translated via `romm_fs_slug`.

        RomM 4.x to 5.3 runs this through its task runner; 5.4 refuses
        `scan_library` there and takes `POST /api/tasks/scan` instead. The
        older /api/scan is gone and returned 404, which looked like a broken
        service rather than a moved endpoint.
        """
        if fs_slug is not None:
            if (not isinstance(fs_slug, str) or not fs_slug
                    or fs_slug != fs_slug.strip() or fs_slug in (".", "..")
                    or "/" in fs_slug or "\\" in fs_slug
                    or any(ord(c) < 32 for c in fs_slug)):
                log.warning("refusing unsafe romm rescan folder %r", fs_slug)
                return False
            platform_slug = fs_slug
        else:
            from .platforms import romm_fs_slug
            platform_slug = romm_fs_slug(platform_slug) if platform_slug else None
        base = self._config.base_url.rstrip("/")
        response = None
        # RomM 5.4 stopped running `scan_library` on demand through the
        # generic task runner -- it answers 400 "Task 'scan_library' cannot be
        # run" -- and added `POST /api/tasks/scan` for token-authenticated
        # clients instead. That endpoint takes a ScanPayload, so the scan can
        # be narrowed to the one platform folder an import just touched.
        # Proven against a live RomM 5.4.0. Anything older answers 404 or 405
        # and falls through to the task-runner path below.
        if self._scan_endpoint is not False:
            with self._deferred_lock:
                wanted = self._deferred_scan | {platform_slug or None}
                self._deferred_scan.clear()
            body: dict = {"type": "quick"}
            if None not in wanted:
                body["platform_fs_slugs"] = sorted(wanted)
            try:
                response = self._session.post(
                    f"{base}/api/tasks/scan", json=body,
                    headers=self._headers(), timeout=self._config.timeout)
            except requests.RequestException as err:
                log.warning("romm rescan failed: %s", err)
                # Keep platforms an earlier 409 deferred, so the retry timer
                # or the next import still asks for them.
                with self._deferred_lock:
                    self._deferred_scan |= wanted - {platform_slug or None}
                return False
            if response.status_code in (404, 405):
                self._scan_endpoint = False
                response = None
            else:
                self._scan_endpoint = True
                if response.status_code == 409:
                    # "Quick Scan is already running": one library scan at a
                    # time. The running scan may cover another platform, or be
                    # past this one's folder, so ask again once it is done.
                    # Not a failure: the file is on disk either way.
                    self._defer_scan(wanted)
                    return True
                with self._deferred_lock:
                    if response.ok:
                        self._deferred_attempts = 0
                    else:
                        # Reported below; keep what earlier 409s deferred.
                        self._deferred_scan |= wanted - {platform_slug or None}

        payload: dict = {"scan_type": "quick"}
        if platform_slug:
            payload["platforms"] = [platform_slug]
        if response is None:
            try:
                response = self._session.post(
                    f"{base}/api/tasks/run/{self._scan_task}", json=payload,
                    headers=self._headers(), timeout=self._config.timeout)
            except requests.RequestException as err:
                log.warning("romm rescan failed: %s", err)
                return False

        # RomM renamed this task between 4.x and 5.x -- `scan` became
        # `scan_library`, and 5.x answers the old name with a 4xx whose body
        # lists the real ones. Proven against a live RomM 5.1.0: the old
        # name failed there and was reported as a PERMISSION problem, which
        # sent the operator hunting through RomM's user settings for a
        # setting that was never involved. Learn the name, once, and retry.
        if (not response.ok and self._scan_endpoint is not True
                and self._scan_task in str(response.text or "")):
            for name in ("scan_library", "scan"):
                if name == self._scan_task:
                    continue
                if name not in str(response.text or ""):
                    continue
                log.info("romm names its scan task %r on this version", name)
                self._scan_task = name
                try:
                    response = self._session.post(
                        f"{base}/api/tasks/run/{name}", json=payload,
                        headers=self._headers(),
                        timeout=self._config.timeout)
                except requests.RequestException as err:
                    log.warning("romm rescan failed: %s", err)
                    return False
                break

        if response.status_code in (401, 403) and                 "not found" not in str(response.text or "").lower():
            # Distinguished from a generic failure because the fix is specific
            # and otherwise invisible: the service account needs the task
            # permission in RomM. Everything else about the import worked.
            log.warning(
                "romm rescan refused (%s): the account %r cannot run tasks. "
                "Grant it task permission in RomM, or the library picks the "
                "ROM up on its next scheduled scan.",
                response.status_code, self._config.username or "(token)")
            return False
        if not response.ok:
            log.warning("romm rescan rejected: %s %s", response.status_code,
                        str(response.text or "")[:160])
            return False
        return True
