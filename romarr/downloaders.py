"""Download clients.

Radarr, Sonarr and Lidarr all accept both protocols an indexer can offer and
route each release to a client that speaks it. ROMarr accepted only torrents,
and only through qBittorrent, which made every usenet indexer in Prowlarr dead
weight -- results came back, scored fine, and were then refused.

Each client here answers three questions the service needs:

  * does it speak this protocol
  * is it reachable
  * take this release

Nothing else. Queue inspection stays with qBittorrent because that is where
the import path reads completed downloads from; the usenet clients report
completion through their own history, which is read the same way.

ON API KEYS: Prowlarr embeds its key in the download links it hands out, and
for usenet there is no keyless alternative -- a magnet has no NZB equivalent.
Radarr and Sonarr both pass that URL to the download client, which fetches it
server-side. That is safe as long as the key never reaches a browser or a log,
which is what sanitise_for_display exists for. Refusing keyed URLs outright, as
this once did, does not protect anything: it just means usenet never works.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import socket
import secrets
import tempfile
import threading
import time
import uuid
import zlib
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urljoin, urlparse, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from .mdm import (
    LedgerUnreadable,
    MdmDirectClient,
    MdmDirectConfig,
    MdmTorrentClient,
    MdmTorrentConfig,
    read_ledger,
    retry_sharing,
)
from .nntp import BuiltinNzbClient, BuiltinNzbConfig, _origin_key

log = logging.getLogger(__name__)


def _torrent_tag(download_id: str) -> str:
    """Return the ROMarr torrent correlation tag for qBit or MDM job IDs."""
    raw = str(download_id or "")
    for prefix in ("qbit-tag:", "mdm-tag:"):
        if raw.startswith(prefix):
            return raw[len(prefix):]
    return ""


def _bounded_timeout(base: float, deadline: float | None) -> float | None:
    """Return bounded request timeout before `deadline`, or None if expired."""
    base_val = float(base or 30)
    if deadline is None:
        return base_val
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return max(0.01, min(base_val, remaining))


def _finite(value) -> float | None:
    """`value` as a number, or None when it is not a finite one."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _usenet_job(name: str, state: str, percent: float, *, speed: float = 0,
                eta: float | None = None, detail: str = "") -> dict:
    """One Usenet job as the queue page reads it, with its name."""
    return {"name": name, "progress": round(max(0.0, min(100.0, percent)), 1),
            "eta": int(eta) if eta and 0 < eta < 8640000 else None,
            "speed": max(0, int(speed)), "dl_state": state,
            "dl_detail": _without_url_secrets(detail)[:300]}


class _UsenetJobs:
    """Queue progress and the stall check, for a client that lists its jobs.

    `_jobs` returns every job by id as `_usenet_job` makes it, and raises when
    the client does not answer.
    """

    def _jobs(self, deadline: float) -> dict[str, dict]:
        raise NotImplementedError

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read progress of our jobs within the queue's shared deadline."""
        if not self.configured:
            return {}
        try:
            jobs = self._jobs(time.monotonic() + 2 if deadline is None else deadline)
        except RuntimeError:
            return {}
        return {job_id: {key: value for key, value in job.items() if key != "name"}
                for job_id, job in jobs.items()}

    def monitor_jobs(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read job progress with display names for the dashboard monitor.

        Unlike `progress()`, leaves `RuntimeError` uncaught so the monitor marks
        unreachable clients offline instead of reporting them healthy and idle.
        """
        if not self.configured:
            return {}
        return self._jobs(time.monotonic() + 2 if deadline is None else deadline)

    def active_downloads(self) -> list[dict]:
        """Every job as the stall check reads it; raises when there is no answer.

        A Usenet job has no seeds to wait for: it runs, waits its turn or
        fails, and the client says which. So a job that has not failed is
        alive, whatever its speed.
        """
        jobs = self._jobs(time.monotonic() + self._config.timeout)
        return [{"id": job_id, "name": job["name"], "state": job["dl_state"],
                 "progress": 0.0 if job["dl_state"] == "error" else job["progress"] / 100,
                 "worker_active": job["dl_state"] != "error"}
                for job_id, job in jobs.items()]


@dataclass(frozen=True)
class SabConfig:
    base_url: str
    api_key: str = ""
    category: str = "romarr"
    timeout: int = 30
    remove_completed: bool = False


_MAX_NZB_UPLOAD_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class GrabRefusal:
    """Why an indexer would not hand over a release's NZB.

    The same split Sonarr and Radarr make in UsenetClientBase: a 404 or 410
    means this release is no longer available, and any other HTTP error means
    the indexer refused (a rate limit, a grab quota, an outage, a rejected
    key), which says nothing about the release.
    """

    detail: str
    unavailable: bool = False
    #: Seconds the indexer asked for in Retry-After, or None when it said nothing usable.
    retry_after: float | None = None


class NzbDownloadRefused(Exception):
    """The indexer answered the NZB download with an HTTP error status."""

    def __init__(self, refusal: GrabRefusal):
        """Carry the refusal; never the URL, which holds the indexer's API key."""
        self.refusal = refusal
        super().__init__(refusal.detail)


def retry_after_seconds(response) -> float | None:
    """Seconds from a Retry-After header in either legal form, bounded to a day.

    Separate from `_retry_after`, which caps at minutes because its caller
    sleeps on it; this value only times an indexer backoff.
    """
    header = str((getattr(response, "headers", {}) or {}).get("Retry-After", "") or "")
    if not header or len(header) > 128:
        return None
    try:
        if re.fullmatch(r"[0-9]+", header):
            delay = int(header)
        else:
            when = parsedate_to_datetime(header)
            if when.tzinfo is None:  # HTTP dates are GMT
                when = when.replace(tzinfo=UTC)
            delay = when.timestamp() - time.time()
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None
    if not math.isfinite(delay) or delay <= 0:
        return None
    return min(float(delay), 86400.0)


def _refusal_for(response) -> GrabRefusal | None:
    """Classify an HTTP error answer to an NZB download, None if it is not one."""
    status = getattr(response, "status_code", None)
    if not isinstance(status, int) or status < 400:
        return None
    if status in (404, 410):
        return GrabRefusal(f"the NZB is no longer available on the indexer (HTTP {status})",
                           unavailable=True)
    reason = "grab limit reached" if status == 429 else "the indexer refused the NZB download"
    return GrabRefusal(f"{reason} (HTTP {status})", retry_after=retry_after_seconds(response))


#: Newznab error codes meaning the item itself is gone; every other code is
#: the indexer refusing (credentials, account, request or download limits).
_NEWZNAB_ITEM_GONE = frozenset({300})
_NEWZNAB_ERROR = re.compile(rb"<error\b[^>]*\bcode\s*=\s*[\"']?(\d{1,4})", re.IGNORECASE)


def _newznab_refusal(data: bytes, retry_after: float | None = None) -> GrabRefusal | None:
    """A Newznab ``<error code="..."/>`` answered with HTTP 200 in place of an NZB.

    Some indexers report a used up grab limit this way (code 501, or 500 for
    the API limit) rather than with an HTTP status. Sonarr and Radarr reject
    it as an invalid NZB instead of passing the URL on. ``retry_after`` is the
    response's Retry-After, kept for a refusal as it is for an HTTP error.
    """
    match = _NEWZNAB_ERROR.search(data[:4096])
    if match is None:
        return None
    code = int(match.group(1))
    if code in _NEWZNAB_ITEM_GONE:
        return GrabRefusal(f"the NZB is no longer available on the indexer (newznab error {code})",
                           unavailable=True)
    reason = "grab limit reached" if code in (500, 501) else "the indexer refused the NZB download"
    return GrabRefusal(f"{reason} (newznab error {code})", retry_after=retry_after)


#: Members one gzipped NZB may hold; concatenated files have a handful.
_MAX_GZIP_MEMBERS = 1000
#: Input handed to the decompressor at a time, so that the bytes left over at
#: the end of a member (copied by zlib) never exceed it.
_GZIP_CHUNK = 64 * 1024
_NON_ZERO = re.compile(rb"[^\0]")


def _gunzip_bounded(data: bytes, limit: int) -> bytes:
    """Every member of a gzip stream, at most ``limit`` bytes in all; b"" if it is corrupt.

    A gzip file can hold several members one after another (concatenated
    .gz files); a decompressor stops at the end of the first, so each next
    member gets its own, under the one limit. More than `_MAX_GZIP_MEMBERS`
    counts as corrupt: empty members add no output, so the size limit alone
    would not bound the work.
    """
    out = bytearray()
    view = memoryview(data)
    pos = 0
    for _ in range(_MAX_GZIP_MEMBERS):
        # Zero padding after the last member is not another member.
        start = _NON_ZERO.search(data, pos)
        if start is None:
            return bytes(out)
        pos = start.start()
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
        while not unpacker.eof:
            if pos >= len(data):
                return b""                    # a member cut short
            chunk = view[pos:pos + _GZIP_CHUNK]
            try:
                out += unpacker.decompress(chunk, limit - len(out))
            except zlib.error:
                return b""
            if len(out) >= limit:
                return bytes(out)             # at the limit: over it
            pos += len(chunk) - len(unpacker.unused_data)
    return bytes(out) if _NON_ZERO.search(data, pos) is None else b""


#: Redirects followed for one NZB when each is checked (`redirect_allowed`).
_MAX_NZB_REDIRECTS = 5


_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")


def _is_public_ip(raw: str) -> bool:
    """True only when ``raw`` is a globally-routable IP (rejecting NAT64/mapped private IPv4)."""
    addr = ipaddress.ip_address(raw)
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped.is_global
        if addr in _NAT64_PREFIX:
            embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
            return embedded.is_global
    return addr.is_global


def _resolve_public_addresses(url: str) -> list | None:
    """Resolve ``url`` once and return stream addresses only if every IP is global."""
    try:
        parts = urlsplit(str(url or ""))
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        host = parts.hostname
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        try:
            addr = ipaddress.ip_address(host)
            if not _is_public_ip(host):
                return None
            family = socket.AF_INET6 if addr.version == 6 else socket.AF_INET
            sockaddr = (str(addr), port, 0, 0) if addr.version == 6 else (str(addr), port)
            return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]
        except ValueError:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not infos:
                return None
            if not all(_is_public_ip(info[4][0]) for info in infos):
                return None
            return list(infos)
    except (ValueError, OSError):
        return None


def _make_pinned_adapter(pinned_addresses: list) -> HTTPAdapter:
    """HTTPAdapter whose connections dial only ``pinned_addresses`` (no re-lookup)."""
    def _dial_pinned(conn):
        last = None
        for family, kind, protocol, _, address in pinned_addresses:
            sock = None
            try:
                sock = socket.socket(family, kind, protocol)
                sock.settimeout(conn.timeout)
                sock.connect(address)
                return sock
            except OSError as exc:
                last = exc
                if sock is not None:
                    sock.close()
        raise OSError("Pinned redirect target connection failed") from last

    class _PinnedHTTPConnection(HTTPConnection):
        def _new_conn(self):
            return _dial_pinned(self)

    class _PinnedHTTPSConnection(HTTPSConnection):
        def _new_conn(self):
            return _dial_pinned(self)

    class _PinnedHTTPPool(HTTPConnectionPool):
        ConnectionCls = _PinnedHTTPConnection

    class _PinnedHTTPSPool(HTTPSConnectionPool):
        ConnectionCls = _PinnedHTTPSConnection

    class _PinnedAdapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            super().init_poolmanager(*args, **kwargs)
            self.poolmanager.pool_classes_by_scheme = dict(
                self.poolmanager.pool_classes_by_scheme
            )
            self.poolmanager.pool_classes_by_scheme["http"] = _PinnedHTTPPool
            self.poolmanager.pool_classes_by_scheme["https"] = _PinnedHTTPSPool

    return _PinnedAdapter()


def _get_checking_redirects(get_fn, url: str, *, timeout: float, allowed,
                            use_pinned_session: bool = False):
    """GET ``url``, following a redirect only where ``allowed(target)`` says so.

    ``allowed(target)`` may return ``False`` (block), ``True`` (allow via caller
    session), or a non-empty list of validated ``getaddrinfo`` tuples to pin the
    next hop's TCP connection against DNS rebinding.

    Returns the final response, or None when a redirect goes somewhere not
    allowed (or there are too many): the caller then hands over the URL.
    """
    current = url
    pinned_addrs: list | None = None
    for _ in range(_MAX_NZB_REDIRECTS + 1):
        if pinned_addrs and use_pinned_session:
            pinned_session = requests.Session()
            pinned_session.trust_env = False
            ca_bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
            if ca_bundle:
                pinned_session.verify = ca_bundle
            adapter = _make_pinned_adapter(pinned_addrs)
            pinned_session.mount("http://", adapter)
            pinned_session.mount("https://", adapter)
            try:
                response = pinned_session.get(
                    current, timeout=timeout, stream=True, allow_redirects=False
                )
            except Exception:
                pinned_session.close()
                raise
            # Keep pinned_session alive until caller closes response on return;
            # on redirect we close it below.
            active_pinned = pinned_session
        else:
            active_pinned = None
            response = get_fn(current, timeout=timeout, stream=True, allow_redirects=False)
        status = int(getattr(response, "status_code", 200) or 200)
        location = str((getattr(response, "headers", None) or {}).get("Location") or "").strip()
        if status not in (301, 302, 303, 307, 308) or not location:
            return response
        with suppress(Exception):
            response.close()
        if active_pinned is not None:
            with suppress(Exception):
                active_pinned.close()
        current = urljoin(current, location)
        decision = allowed(current)
        if not decision:
            return None
        pinned_addrs = decision if isinstance(decision, list) else None
    return None


def _fetch_nzb_for_upload(
    session,
    url: str,
    *,
    timeout: float,
    client_name: str,
    max_bytes: int = _MAX_NZB_UPLOAD_BYTES,
    redirect_allowed=None,
) -> bytes | None:
    """Fetch an NZB over HTTP(S) so the download client receives bytes instead of a URL.

    SABnzbd and NZBGet frequently run in separate containers or behind a VPN
    without a route to Prowlarr or the upstream Usenet indexer (which Prowlarr
    redirects to). Fetching the NZB in ROMarr and uploading it directly means
    only ROMarr needs access to Prowlarr and the indexer (#391). The URL
    carries the indexer API key, so it is never logged.

    ``redirect_allowed``, when given, is asked about every redirect before it
    is followed; one it refuses hands the client the URL.

    Returns None when the client should be handed the URL instead. Raises
    NzbDownloadRefused when the indexer answered with an HTTP error or a
    Newznab error document: the client would get the same answer, so handing
    it the URL would only send it back to the indexer.
    """
    try:
        scheme = urlsplit(str(url or "")).scheme.lower()
    except ValueError:            # malformed, such as an unclosed IPv6 bracket
        return None
    if scheme not in ("http", "https"):
        return None
    get_fn = getattr(session, "get", None)
    if not callable(get_fn):
        return None
    try:
        if redirect_allowed is None:
            response = get_fn(url, timeout=timeout, stream=True)
        else:
            response = _get_checking_redirects(
                get_fn, url, timeout=timeout, allowed=redirect_allowed,
                use_pinned_session=isinstance(session, requests.Session),
            )
            if response is None:
                log.warning("%s: the nzb link redirects outside the configured indexers; "
                            "handing over the url", client_name)
                return None
        response.raise_for_status()
        chunks: list[bytes] = []
        total = 0
        iter_fn = getattr(response, "iter_content", None)
        stream = (
            iter_fn(chunk_size=64 * 1024)
            if callable(iter_fn)
            else [getattr(response, "content", b"")]
        )
        for chunk in stream:
            if not isinstance(chunk, bytes) or not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                log.warning("%s: nzb exceeds the size limit; handing over the url", client_name)
                return None
            chunks.append(chunk)
    except requests.HTTPError as err:
        response = getattr(err, "response", None)
        refusal = _refusal_for(response)
        if refusal is not None:
            with suppress(Exception):
                response.close()
            log.warning("%s: %s", client_name, refusal.detail)
            raise NzbDownloadRefused(refusal) from None
        log.warning("could not fetch the nzb for %s: %s", client_name, err.__class__.__name__)
        return None
    except (requests.RequestException, ValueError) as err:
        log.warning("could not fetch the nzb for %s: %s", client_name, err.__class__.__name__)
        return None
    data = b"".join(chunks)
    if data[:2] == b"\x1f\x8b":
        # A gzipped NZB (.nzb.gz), unpacked within the same size limit.
        unpacked = _gunzip_bounded(data, max_bytes + 1)
        if len(unpacked) > max_bytes:
            log.warning("%s: nzb exceeds the size limit; handing over the url", client_name)
            return None
        if not unpacked:
            # Corrupt: its raw bytes are not read as an NZB, whatever they hold.
            log.warning("%s: fetched gzip is corrupt; handing over the url", client_name)
            return None
        # An NZB, or a Newznab error document the check below reads.
        data = unpacked
    if b"<nzb" not in data[:4096].lower():
        refusal = _newznab_refusal(data, retry_after_seconds(response))
        if refusal is not None:
            log.warning("%s: %s", client_name, refusal.detail)
            raise NzbDownloadRefused(refusal)
        log.warning("%s: fetched document is not an nzb; handing over the url", client_name)
        return None
    return data


class SABnzbd(_UsenetJobs):
    """SABnzbd, via its api endpoint."""

    protocol = "usenet"
    name = "SABnzbd"

    #: `add` accepts the release title -- see hand_off. Declared rather than
    #: inferred from the signature because the caller holds a client it knows
    #: nothing else about, and handing the keyword to one that cannot take it
    #: is a TypeError in the middle of a grab.
    TAKES_NAME = True

    def __init__(self, config: SabConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._added = threading.local()

    #: The id of the job the last `add` on this thread created, or "".
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    #: The GrabRefusal from the last `add` on this thread, or None.
    @property
    def last_refusal(self) -> GrabRefusal | None:
        return getattr(self._added, "refusal", None)

    #: Whether the last `add` on this thread fetched the NZB itself (not addurl).
    @property
    def last_fetched_nzb(self) -> bool:
        return getattr(self._added, "fetched", False)

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.api_key)

    def _call(self, mode: str, _timeout: float | None = None, **params) -> dict | None:
        """Query the SABnzbd HTTP API with an optional bounded timeout."""
        if _timeout is not None and float(_timeout) <= 0:
            return None
        url = f"{self._config.base_url.rstrip('/')}/api"
        query = {"mode": mode, "output": "json", "apikey": self._config.api_key, **params}
        req_timeout = self._config.timeout if _timeout is None else max(0.01, min(float(self._config.timeout), float(_timeout)))
        try:
            response = self._session.get(url, params=query, timeout=req_timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as err:
            # The key is in the query string, so never log the URL itself.
            log.warning("sabnzbd %s failed: %s", mode, err.__class__.__name__)
            return None

    HEALTH_TIMEOUT = 5

    def reachable(self) -> bool:
        if not self.configured:
            return False
        out = self._call("version", _timeout=self.HEALTH_TIMEOUT)
        return bool(out and out.get("version"))

    #: Upper bound for an NZB ROMarr fetches on SABnzbd's behalf.
    MAX_NZB_BYTES = _MAX_NZB_UPLOAD_BYTES

    def add(self, url: str, *, name: str = "") -> bool:
        """Fetch the NZB and upload it via mode=addfile, falling back to mode=addurl (#391).

        An NZB the indexer refused is never handed to SABnzbd as a URL: the
        add fails and `last_refusal` says why.
        """
        self._added.job_id = ""
        self._added.refusal = None
        self._added.fetched = False
        if not self.configured:
            return False
        try:
            data = _fetch_nzb_for_upload(
                self._session,
                url,
                timeout=self._config.timeout,
                client_name="sabnzbd",
                max_bytes=self.MAX_NZB_BYTES,
            )
        except NzbDownloadRefused as refused:
            self._added.refusal = refused.refusal
            return False
        self._added.fetched = data is not None
        if data is not None:
            return self.add_nzb(data, name=name)
        params = {"name": url, "cat": self._config.category}
        if name:
            params["nzbname"] = name
        out = self._call("addurl", **params)
        if not out or not out.get("status"):
            log.warning("sabnzbd rejected the nzb")
            return False
        # SABnzbd's id for the job. History reports it back as `nzo_id`, so
        # the import sweep can pair the finished job with its queue row
        # without trusting that the job kept the title it was given. Kept
        # per thread, and read straight after `add` by hand_off_with_id.
        ids = out.get("nzo_ids") or []
        self._added.job_id = str(ids[0]) if ids else ""
        return True

    def add_nzb(self, data: bytes, *, name: str = "") -> bool:
        """Upload an NZB document (mode=addfile) rather than a URL to fetch.

        For NZBs ROMarr fetched itself -- Arcade Punks ships its NZBs zipped,
        and the zip is opened and checked here before anything is queued.
        """
        self._added.job_id = ""
        if not self.configured or not data:
            return False
        filename = (str(name or "romarr").strip() or "romarr") + ".nzb"
        params = {"mode": "addfile", "output": "json",
                  "apikey": self._config.api_key, "cat": self._config.category}
        if name:
            params["nzbname"] = name
        try:
            response = self._session.post(
                f"{self._config.base_url.rstrip('/')}/api", params=params,
                files={"name": (filename, data, "application/x-nzb")},
                timeout=max(self._config.timeout, 120))
            response.raise_for_status()
            out = response.json()
        except (requests.RequestException, ValueError) as err:
            log.warning("sabnzbd addfile failed: %s", err.__class__.__name__)
            return False
        if not out or not out.get("status"):
            log.warning("sabnzbd rejected the nzb")
            return False
        ids = out.get("nzo_ids") or []
        self._added.job_id = str(ids[0]) if ids else ""
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished items in our category, paged across the full history."""
        if not self.configured:
            return []
        self._last_api_error = False
        page_size = 100
        start = 0
        done: list[dict] = []
        seen_ids: set[str] = set()
        seen_pages: set[tuple[str, ...]] = set()
        budget = float(timeout) if timeout is not None else float(getattr(self._config, "timeout", 30) or 30)
        deadline = time.monotonic() + max(0.01, budget)
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                # A partial history walk must not look authoritative to
                # stall detection: mark an error so liveness stays unknown.
                self._last_api_error = True
                break
            call_timeout = max(0.01, rem)
            out = self._call("history", _timeout=call_timeout, start=start,
                             limit=page_size, category=self._config.category)
            history = (out or {}).get("history") if isinstance(out, dict) else None
            if not isinstance(history, dict):
                self._last_api_error = True
                break
            slots = history.get("slots") or []
            if not slots:
                break
            page = tuple(str(row.get("nzo_id") or "") for row in slots if isinstance(row, dict))
            if page in seen_pages:
                # Avoid looping forever if an older server ignores `start`.
                break
            seen_pages.add(page)
            for s in slots:
                if not isinstance(s, dict):
                    continue
                if str(s.get("status", "")).lower() != "completed":
                    continue
                job_id = str(s.get("nzo_id") or "")
                if job_id and job_id in seen_ids:
                    continue
                if job_id:
                    seen_ids.add(job_id)
                done.append({
                    "name": s.get("name", ""),
                    "content_path": s.get("storage") or "",
                    "save_path": s.get("storage") or "",
                    "state": s.get("status", ""),
                    "id": job_id,
                })
            if len(slots) < page_size:
                break
            start += len(slots)
        return done

    def job_completed(self, job_id: str, timeout: float | None = None) -> bool | None:
        """Direct single-job lookup by nzo_id so stall checks never miss older history."""
        if not self.configured:
            return None
        job_id = str(job_id or "").strip()
        if not job_id or not re.fullmatch(r"[\w-]+", job_id):
            return False
        out = self._call("history", _timeout=timeout, nzo_ids=job_id)
        history = (out or {}).get("history") if isinstance(out, dict) else None
        if not isinstance(history, dict):
            return None
        for slot in history.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            if str(slot.get("nzo_id") or "") != job_id:
                continue
            return str(slot.get("status") or "").lower() != "failed"
        return False

    @property
    def remove_completed(self) -> bool:
        """Whether an imported job and its files are to be removed."""
        return self._config.remove_completed

    def forget_completed(self, job_id: str) -> bool:
        """Take one finished job out of the history.

        It goes to SABnzbd's archive, as Sonarr and Radarr do it, so SABnzbd
        can still recognise a duplicate. The files are not touched: SABnzbd
        never deletes those of a completed job, even with `del_files`.
        """
        # These words are commands here and a comma makes a list. An id is
        # "SABnzbd_nzo_..." or, from SABnzbd 5, a UUID.
        job_id = str(job_id or "")
        if job_id.lower() in ("all", "failed", "completed") or not re.fullmatch(r"[\w-]+", job_id):
            return False
        out = self._call("history", name="delete", value=job_id, archive=1)
        return bool(out and out.get("status"))

    #: SABnzbd's queue states in the words the queue page knows.
    _QUEUE_STATES = {"downloading": "downloading", "fetching": "downloading",
                     "queued": "queuedDL", "propagating": "queuedDL", "grabbing": "queuedDL",
                     "checking": "checkingDL", "paused": "pausedDL"}
    #: And its history states. Any other one there is a step of unpacking.
    _HISTORY_STATES = {"queued": "queuedPP", "completed": "downloaded", "failed": "error"}

    @staticmethod
    def _seconds_left(text) -> int | None:
        """SABnzbd's "H:MM:SS" or "D:HH:MM:SS" in seconds."""
        parts = str(text or "").split(":")
        if not 3 <= len(parts) <= 4 or not all(part.isdecimal() for part in parts):
            return None
        days, hours, minutes, seconds = ([0] * (4 - len(parts))) + [int(part) for part in parts]
        return ((days * 24 + hours) * 60 + minutes) * 60 + seconds

    def _jobs(self, deadline: float) -> dict[str, dict]:
        """Every job in our category, waiting, running, unpacking or finished.

        SABnzbd moves a job from its queue to its history when the download
        ends, before it repairs and unpacks it. The queue is read first, so a
        job that moves between the two reads is still found.
        """
        def read(mode: str, **params) -> dict:
            out = self._call(mode, _timeout=deadline - time.monotonic(),
                             category=self._config.category, **params)
            body = (out or {}).get(mode)
            if not isinstance(body, dict):
                raise RuntimeError(f"SABnzbd did not give its {mode}")
            return body

        queue = read("queue")
        history_slots: list[dict] = []
        seen_pages: set[tuple[str, ...]] = set()
        page_size = 100
        start = 0
        while True:
            if start > 0 and (deadline - time.monotonic()) <= 0.05:
                break
            try:
                page_body = read("history", start=start, limit=page_size)
            except Exception:
                if start > 0:
                    # Preserve already-collected queue and recent history slots.
                    break
                raise
            slots = page_body.get("slots") or []
            if not slots:
                break
            page = tuple(str(row.get("nzo_id") or "") for row in slots if isinstance(row, dict))
            if page in seen_pages:
                break
            seen_pages.add(page)
            history_slots.extend(slots)
            if len(slots) < page_size:
                break
            start += len(slots)
        jobs = {}
        speed = _finite(queue.get("kbpersec")) or 0
        for slot in queue.get("slots") or []:
            size = _finite(slot.get("mb")) if isinstance(slot, dict) else None
            left = _finite(slot.get("mbleft")) if size is not None else None
            if left is None or not slot.get("nzo_id"):
                continue
            state = self._QUEUE_STATES.get(str(slot.get("status") or "").lower(), "unknown")
            if state == "queuedDL" and queue.get("paused") is True:
                state = "pausedDL"
            running = state == "downloading"
            jobs[str(slot["nzo_id"])] = _usenet_job(
                str(slot.get("filename") or ""), state, 100 * (size - left) / size if size > 0 else 0,
                speed=speed * 1024 if running else 0,
                eta=self._seconds_left(slot.get("timeleft")) if running else None)
            if running:
                speed = 0   # One speed for all of SABnzbd, so it is given once.
        for slot in history_slots:
            if not isinstance(slot, dict) or not slot.get("nzo_id"):
                continue
            state = self._HISTORY_STATES.get(str(slot.get("status") or "").lower(), "unpacking")
            detail = {"unpacking": "action_line", "error": "fail_message"}.get(state, "")
            jobs[str(slot["nzo_id"])] = _usenet_job(
                str(slot.get("name") or ""), state, 100, detail=str(slot.get(detail) or ""))
        return jobs

    #: Every missing-articles failure SABnzbd has written since at least 2.3
    #: ("Aborted, cannot be completed", "Download failed - Not on your
    #: server(s)", "Download might fail, only ... available") ends in this
    #: link, and the link is appended outside SABnzbd's translation, so it
    #: reads the same in every UI language.
    NOT_COMPLETE_LINK = "sabnzbd.org/not-complete"

    #: The other reasons that blame the release, in SABnzbd's English wording,
    #: unchanged from 2.3 to 5.1. A translated install only has the link above
    #: recognised.
    RELEASE_FAULTS = (
        "encryption detected",
        "unwanted extension detected",
        "requires a password",
        "crc error",
        "corrupt rar file",
        "unusable rar file",
        "failed to verify",
        "repairing failed",
    )

    @classmethod
    def _release_fault(cls, reason: str) -> bool:
        """Whether SABnzbd's reason blames the release rather than this machine.

        Deliberately narrow. A full disk, a failed move, a post-processing
        script, or wording from a version or language not listed here is left
        to the stall timeout exactly as before: blocklisting a release for a
        local fault would burn through good releases a sweep at a time.
        """
        text = reason.lower()
        if "disk" in text:
            # "Repairing failed, Disk full" shares its prefix with a bad release.
            return False
        return (cls.NOT_COMPLETE_LINK in text
                or any(marker in text for marker in cls.RELEASE_FAULTS))

    def failed_jobs(self) -> list[dict]:
        """Jobs in our category that SABnzbd gave up on, and why.

        Most fail within seconds of being added -- articles gone from every
        server, a password, an extension the operator refuses -- and none will
        ever reach `completed`, so without this the queue row sits out the
        whole stall timeout before anything retires it.
        """
        if not self.configured:
            return []
        # Page the failed history so a backlog of old failures cannot hide the
        # job that is currently blocking a queue row. SABnzbd's history API
        # accepts start and limit alongside failed_only.
        page_size = 100
        start = 0
        jobs = []
        seen_ids = set()
        seen_pages = set()
        while True:
            out = self._call("history", start=start, limit=page_size,
                             category=self._config.category, failed_only=1)
            slots = ((out or {}).get("history") or {}).get("slots") or []
            if not slots:
                break
            page = tuple(str(row.get("nzo_id") or "") for row in slots)
            if page in seen_pages:
                # Avoid looping forever if an older server ignores the offset.
                break
            seen_pages.add(page)
            for row in slots:
                # failed_only has been in the API since at least 2.3; checking
                # status as well costs nothing if a build ignores that filter.
                if str(row.get("status", "")).lower() != "failed":
                    continue
                job_id = str(row.get("nzo_id") or "")
                if job_id and job_id in seen_ids:
                    continue
                if job_id:
                    seen_ids.add(job_id)
                reason = str(row.get("fail_message") or "")
                jobs.append({
                    "name": row.get("name", ""),
                    "id": job_id,
                    "detail": reason,
                    "release_fault": self._release_fault(reason),
                })
            if len(slots) < page_size:
                break
            start += len(slots)
        return jobs


@dataclass(frozen=True)
class NzbgetConfig:
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"
    timeout: int = 30


class NZBGet(_UsenetJobs):
    """NZBGet, via its JSON-RPC endpoint."""

    protocol = "usenet"
    name = "NZBGet"

    #: See hand_off, and SABnzbd.TAKES_NAME for why it is a declaration.
    TAKES_NAME = True

    def __init__(self, config: NzbgetConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._added = threading.local()
        #: The configured Prowlarr and indexer URLs ROMarr may fetch NZBs from,
        #: set by ROMarr as for the built-in NNTP client.
        self.allowed_origins_provider = None

    def _fetches(self, url: str) -> bool:
        """Whether ROMarr fetches this NZB itself rather than handing NZBGet the URL.

        Only from a configured Prowlarr or indexer origin: a link a search
        result or a paste supplies is not requested from ROMarr's network, and
        NZBGet fetches it from its own, as it always has.
        """
        target = _origin_key(url)
        provider = self.allowed_origins_provider
        if target is None or not callable(provider):
            return False
        try:
            origins = list(provider() or ())
        except Exception:  # noqa: BLE001 - no list means no fetch
            return False
        return any(_origin_key(str(origin)) == target for origin in origins)

    def _resolve_redirect(self, url: str) -> bool | list:
        """Allow redirects from a trusted Prowlarr/indexer URL to configured or public hosts.

        Prowlarr's /download endpoint redirects to the upstream Usenet indexer
        (for example api.nzbgeek.info). Rejecting that redirect forced NZBGet
        to receive Prowlarr's unreachable LAN URL (#769). Private, loopback, and
        link-local targets outside configured origins remain blocked for SSRF safety,
        and public targets return their validated addresses so the connection is
        pinned against DNS rebinding.
        """
        if self._fetches(url):
            return True
        addrs = _resolve_public_addresses(url)
        return addrs if addrs else False

    def _redirect_allowed(self, url: str) -> bool:
        return bool(self._resolve_redirect(url))

    #: The NZBID returned by the last successful `add` on this thread, or "".
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    #: The GrabRefusal from the last `add` on this thread, or None.
    @property
    def last_refusal(self) -> GrabRefusal | None:
        return getattr(self._added, "refusal", None)

    #: Whether the last `add` on this thread fetched the NZB itself (not by URL).
    @property
    def last_fetched_nzb(self) -> bool:
        return getattr(self._added, "fetched", False)

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _rpc(self, method: str, params: list | None = None, _timeout: float | None = None):
        """Send one NZBGet JSON-RPC request with an optional bounded timeout."""
        if _timeout is not None and float(_timeout) <= 0:
            return None
        url = f"{self._config.base_url.rstrip('/')}/jsonrpc"
        auth = None
        if self._config.username:
            auth = (self._config.username, self._config.password)
        req_timeout = (self._config.timeout if _timeout is None
                       else max(0.01, min(float(self._config.timeout), float(_timeout))))
        try:
            response = self._session.post(
                url, json={"method": method, "params": params or [], "id": 1},
                auth=auth, timeout=req_timeout)
            response.raise_for_status()
            return response.json().get("result")
        except (requests.RequestException, ValueError) as err:
            log.warning("nzbget %s failed: %s", method, err.__class__.__name__)
            return None

    def reachable(self) -> bool:
        return bool(self.configured and self._rpc("version"))

    def add(self, url: str, *, name: str = "") -> bool:
        """Fetch the NZB and upload it, falling back to the URL, as SABnzbd does (#391).

        Sonarr fetches the NZB itself for every usenet client, so the indexer's
        answer is seen: an NZB the indexer refused is never handed to NZBGet
        as a URL (it would only take the same answer back to the indexer), and
        `last_refusal` says why. When ROMarr cannot reach the URL, or gets a
        page that is not an NZB, NZBGet is handed the URL as before. So is a
        link outside the configured Prowlarr and indexer origins (`_fetches`).
        """
        self._added.job_id = ""
        self._added.refusal = None
        self._added.fetched = False
        if not self.configured:
            return False
        if not self._fetches(url):
            return self._append(url, name)
        try:
            data = _fetch_nzb_for_upload(self._session, url, timeout=self._config.timeout,
                                         client_name="nzbget",
                                         redirect_allowed=self._resolve_redirect)
        except NzbDownloadRefused as refused:
            self._added.refusal = refused.refusal
            return False
        self._added.fetched = data is not None
        if data is not None:
            return self.add_nzb(data, name=name)
        return self._append(url, name)

    def add_nzb(self, data: bytes, *, name: str = "") -> bool:
        """Queue an NZB document ROMarr already holds (base64 in `append`).

        NZBGet's `append` takes either a URL or the base64 of the NZB itself,
        and only the second works for a zipped NZB: NZBGet does not open a
        zip it fetched. ROMarr unzips and validates it first.
        """
        if not data:
            return False
        return self._append(base64.b64encode(data).decode("ascii"), name)

    def _append(self, content: str, name: str) -> bool:
        # append(NZBFilename, Content, Category, Priority, AddToTop, AddPaused,
        #        DupeKey, DupeScore, DupeMode, PPParameters)
        filename = str(name or "romarr").strip() or "romarr"
        if not filename.lower().endswith(".nzb"):
            filename += ".nzb"
        result = self._rpc("append", [
            filename, content, self._config.category, 0,
            False, False, "", 0, "SCORE", [],
        ])
        # A new-enough NZBGet returns a positive integer NZBID; 0, negative,
        # or falsy values are refusals (legacy servers may return True).
        is_int = isinstance(result, int) and not isinstance(result, bool)
        if not result or (is_int and result <= 0):
            log.warning("nzbget rejected the nzb")
            return False
        self._added.job_id = str(result) if is_int else ""
        return True

    #: NZBGet's group states in the words the queue page knows. Every other
    #: one is a step of checking and unpacking.
    _GROUP_STATES = {"QUEUED": "queuedDL", "FETCHING": "queuedDL", "PAUSED": "pausedDL",
                     "DOWNLOADING": "downloading", "PP_QUEUED": "queuedPP"}

    @staticmethod
    def _whole(row: dict, field: str) -> int:
        """A 64-bit value NZBGet splits in two 32-bit halves."""
        high, low = (int(_finite(row.get(field + half)) or 0) for half in ("Hi", "Lo"))
        return ((high & 0xFFFFFFFF) << 32) | (low & 0xFFFFFFFF)

    def _jobs(self, deadline: float) -> dict[str, dict]:
        """Every job, waiting, running, unpacking or finished.

        The history is read last, so a job that finishes between the reads is
        still found.
        """
        def read(method: str, params: list, kind: type):
            out = self._rpc(method, params, _timeout=deadline - time.monotonic())
            if not isinstance(out, kind):
                raise RuntimeError(f"NZBGet did not answer {method}")
            return out

        status = read("status", [], dict)
        groups = [row for row in read("listgroups", [0], list) if isinstance(row, dict) and row.get("NZBID")]
        history = read("history", [False], list)
        # The 64-bit rate is new in 24.2; older versions give only the other.
        rate = self._whole(status, "DownloadRate") or _finite(status.get("DownloadRate")) or 0
        connections = sum(int(_finite(row.get("ActiveDownloads")) or 0) for row in groups)
        jobs = {}
        for row in groups:
            state = self._GROUP_STATES.get(str(row.get("Status") or "").upper(), "unpacking")
            if state == "queuedDL" and status.get("DownloadPaused") is True:
                state = "pausedDL"
            size, left = self._whole(row, "FileSize"), self._whole(row, "RemainingSize")
            # Files paused inside a job, such as spare par2 files, are not going
            # to be downloaded. When all that is left is paused, the job is.
            paused = self._whole(row, "PausedSize")
            if paused < left:
                size, left = size - paused, left - paused
            percent = 100 * (size - left) / size if size > 0 else 0
            speed = 0
            if state == "downloading" and connections:
                speed = rate * int(_finite(row.get("ActiveDownloads")) or 0) / connections
            elif state in ("queuedPP", "unpacking"):
                percent = 100
            jobs[str(row["NZBID"])] = _usenet_job(
                str(row.get("NZBName") or ""), state, percent, speed=speed,
                eta=left / speed if speed else None,
                detail=str(row.get("PostInfoText") or "") if state == "unpacking" else "")
        for row in history:
            if isinstance(row, dict) and row.get("NZBID"):
                result = str(row.get("Status") or "")
                good = result.upper().startswith("SUCCESS")
                jobs[str(row["NZBID"])] = _usenet_job(
                    str(row.get("NZBName") or ""), "downloaded" if good else "error", 100,
                    detail="" if good else result)
        return jobs

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished NZBGet items, shaped like qBittorrent's."""
        if not self.configured:
            return []
        rows = self._rpc("history", [False], _timeout=timeout) or []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("Status", "")).upper().startswith("SUCCESS"):
                path = row.get("DestDir") or ""
                nzb_id = row.get("NZBID")
                out.append({
                    "id": str(nzb_id) if nzb_id not in (None, "") else "",
                    "name": row.get("NZBName", ""),
                    "content_path": path,
                    "save_path": path,
                    "state": row.get("Status", ""),
                })
        return out


@dataclass(frozen=True)
class NzbVortexConfig:
    base_url: str
    api_key: str = ""
    category: str = ""       # NZBVortex calls these "groups"
    #: NZBVortex serves its API over HTTPS with a certificate it generated for
    #: itself, so demanding a valid chain means it can never connect at all.
    #: Off by default for that reason, and a field rather than a constant so
    #: an operator who put a real certificate in front of it can say so.
    verify_tls: bool = False
    timeout: int = 30


class NZBVortex:
    """NZBVortex, and the challenge-response it will not do without.

    There is no "send the key" mode. The daemon hands out a nonce, the client
    invents one of its own, and the two are hashed with the API key --
    BASE64(SHA256("nonce:cnonce:apikey")) -- so the key itself never crosses
    the wire. Appending `?apikey=` the way every other usenet client would
    gets a refusal and no explanation of it.

    The session id expires without saying when, so a call answered with the
    not-logged-in result is retried once behind a fresh login. Same shape as
    Download Station's sid, for the same reason.
    """

    protocol = "usenet"
    name = "NZBVortex"

    #: See hand_off. NZBVortex takes the NZB as an upload, and the name of the
    #: uploaded file is what it shows in its queue and its history -- so the
    #: release title is the only thing that makes a finished download
    #: findable by the importer.
    TAKES_NAME = True

    #: The one queue state that means finished. The rest of the ladder --
    #: repairing, joining, uncompressing, moving -- are all still in flight,
    #: and 21 and up are the failures.
    DONE_STATE = 20

    #: What the daemon answers when the session id has gone stale.
    NOT_LOGGED_IN = 1

    def __init__(self, config: NzbVortexConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._sid = ""
        self._added = threading.local()

    #: The id returned by the last `add` on this thread, or "".
    @property
    def last_job_id(self) -> str:
        return getattr(self._added, "job_id", "")

    #: The GrabRefusal from the last `add` on this thread, or None.
    @property
    def last_refusal(self) -> GrabRefusal | None:
        return getattr(self._added, "refusal", None)

    #: Whether the last `add` on this thread fetched the NZB (always, when it got one).
    @property
    def last_fetched_nzb(self) -> bool:
        return getattr(self._added, "fetched", False)

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.api_key)

    def _url(self, path: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/api/{path.lstrip('/')}"

    def _fetch(self, path: str, *, _deadline: float | None = None, **kwargs) -> dict | None:
        """Fetch one NZBVortex endpoint JSON payload before `_deadline`."""
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return None
        try:
            response = self._session.get(
                self._url(path), timeout=req_timeout,
                verify=self._config.verify_tls, **kwargs)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as err:
            log.warning("nzbvortex %s failed: %s", path, err.__class__.__name__)
            return None

    def _login(self, *, _deadline: float | None = None) -> bool:
        """Authenticate NZBVortex via challenge-response nonce exchange."""
        body = self._fetch("auth/nonce", _deadline=_deadline)
        nonce = (body or {}).get("authNonce") or (body or {}).get("authnonce")
        if not nonce:
            log.warning("nzbvortex would not issue a nonce")
            return False
        # The client's half of the pair. Random per attempt: reusing one turns
        # the exchange back into a replayable secret, which is the thing the
        # nonce was there to prevent.
        cnonce = secrets.token_hex(16)
        digest = hashlib.sha256(
            f"{nonce}:{cnonce}:{self._config.api_key}".encode()).digest()
        body = self._fetch("auth/login", _deadline=_deadline, params={
            "nonce": nonce, "cnonce": cnonce,
            "hash": base64.b64encode(digest).decode(),
        })
        # The key spelling differs between API levels; both mean the same
        # thing and guessing one of them is a login that silently never works.
        self._sid = str((body or {}).get("sessionID")
                        or (body or {}).get("sessionId") or "")
        if not self._sid:
            log.warning("nzbvortex rejected the API key")
        return bool(self._sid)

    def _call(self, path: str, *, params: dict | None = None,
              files=None, _deadline: float | None = None) -> dict:
        """Call NZBVortex API with session re-authentication on expired sessions."""
        for attempt in range(2):
            if not self._sid and not self._login(_deadline=_deadline):
                return {}
            query = {"sessionid": self._sid, **(params or {})}
            if files is None:
                body = self._fetch(path, params=query, _deadline=_deadline)
            else:
                req_timeout = _bounded_timeout(self._config.timeout, _deadline)
                if req_timeout is None:
                    return {}
                try:
                    response = self._session.post(
                        self._url(path), params=query, files=files,
                        timeout=req_timeout,
                        verify=self._config.verify_tls)
                    response.raise_for_status()
                    body = response.json()
                except (requests.RequestException, ValueError) as err:
                    log.warning("nzbvortex %s failed: %s", path,
                                err.__class__.__name__)
                    return {}
            if body is None:
                return {}
            if body.get("result") == self.NOT_LOGGED_IN and attempt == 0:
                self._sid = ""
                continue
            return body
        return {}

    def reachable(self) -> bool:
        if not self.configured:
            return False
        version = self._fetch("app/appversion")
        # appversion needs no session, so a version with no login means the
        # daemon is up but the key is wrong -- which is worth separating.
        return bool(version) and self._login()

    def add(self, url: str, *, name: str = "") -> bool:
        """Fetch the NZB and upload it. NZBVortex takes no URLs.

        The fetch is the one SABnzbd and NZBGet use (#391): an HTTP error or a
        Newznab error document from the indexer fails the add with
        `last_refusal`, so the grab backs the indexer off and tells a gone NZB
        from a refusal. Anything else that is not an NZB fails the add too:
        there is no URL to fall back to.
        """
        self._added.refusal = None
        self._added.fetched = False
        self._added.job_id = ""
        if not self.configured:
            return False
        try:
            payload = _fetch_nzb_for_upload(self._session, url, timeout=self._config.timeout,
                                            client_name="nzbvortex")
        except NzbDownloadRefused as refused:
            self._added.refusal = refused.refusal
            return False
        if payload is None:
            log.warning("nzbvortex: no nzb to upload")
            return False
        self._added.fetched = True
        filename = f"{name or 'romarr'}.nzb"
        params = {"priority": 0}
        if self._config.category:
            params["groupname"] = self._config.category
        body = self._call("nzb/add", params=params, files={
            "name": (filename, payload, "application/x-nzb")})
        if not body or not body.get("add_uuid"):
            log.warning("nzbvortex rejected the nzb")
            return False
        self._added.job_id = str(body.get("id") or body.get("add_uuid") or "").strip()
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished NZBVortex items, bounded by an optional timeout."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        params = {"limitDone": 100}
        if self._config.category:
            params["groupName"] = self._config.category
        body = self._call("nzb", params=params, _deadline=deadline)
        out = []
        for item in (body or {}).get("nzbs") or []:
            if not isinstance(item, dict):
                continue
            if int(item.get("state") or 0) != self.DONE_STATE:
                continue
            path = item.get("destinationPath") or ""
            out.append({
                "name": item.get("uiTitle", ""),
                "content_path": path,
                "save_path": path,
                "state": "done",
            })
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read active NZBVortex job progress within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        params = {"limitDone": 20}
        if self._config.category:
            params["groupName"] = self._config.category
        body = self._call("nzb", params=params, _deadline=deadline)
        state_map = {
            0: "queuedDL", 1: "downloading", 2: "downloading", 3: "pausedDL",
            4: "checkingDL", 5: "unpacking", 6: "unpacking",
            7: "queuedDL", 8: "checkingDL", 9: "unpacking", 10: "unpacking", 11: "queuedDL",
            self.DONE_STATE: "downloaded", 20: "downloaded",
            21: "error", 22: "error", 23: "error", 24: "error",
        }
        out: dict[str, dict] = {}
        for item in (body or {}).get("nzbs") or []:
            if not isinstance(item, dict):
                continue
            ident = str(item.get("id") or item.get("uiTitle") or "").strip()
            if not ident:
                continue
            code = int(item.get("state") or 0)
            total = int(item.get("totalFileSize") or 0)
            done = int(item.get("downloadedSize") or 0)
            raw_pct = _finite(item.get("progress"))
            if raw_pct is not None:
                pct = round(max(0.0, min(100.0, raw_pct * 100.0 if raw_pct <= 1.0 and total > done else raw_pct)), 1)
            elif total > 0:
                pct = round(max(0.0, min(100.0, (done / total) * 100.0)), 1)
            else:
                pct = 100.0 if code in (self.DONE_STATE, 20) else 0.0
            title = str(item.get("uiTitle") or ident)[:240]
            out[ident] = {
                "name": title,
                "progress": pct,
                "eta": None,
                "speed": 0,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": state_map.get(code, "downloading"),
                "_romarr_exact_title": True,
            }
        return out


@dataclass
class TransmissionConfig:
    """Connection settings and optional destination for Transmission."""
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"
    timeout: int = 30
    save_path: str = ""


class Transmission:
    """Transmission's RPC, and the 409 handshake everybody hits first.

    Every RPC call from a client with no session id is answered **409** with
    an `X-Transmission-Session-Id` header, and the call has to be repeated
    carrying it. That is not an error condition, it is the protocol. A client
    that treats 409 as a failure never adds a single torrent and reports the
    daemon as broken -- which is exactly what it looks like from outside.

    The id is kept and reused: re-challenging on every call doubles every
    request for nothing.
    """

    supports_torrent_file = True
    protocol = "torrent"
    name = "Transmission"
    RPC_PATH = "/transmission/rpc"
    SESSION_HEADER = "X-Transmission-Session-Id"

    def __init__(self, config, session=None):
        """Initialize RPC state, submission identity and synchronization."""
        self._config = config
        self._session = session or requests.Session()
        self._session_id = ""
        self._added = threading.local()
        self.owned_torrents_provider = lambda: ()
        self.queued_torrents_provider = dict
        self._rpc_version = None
        self._default_download_dir = ""
        self._rpc_version_lock = threading.Lock()
        self._selection_lock = threading.RLock()
        self._pending_labels = {}

    def endpoint_id(self):
        """Identify the configured RPC endpoint without storing credentials."""
        parts = urlsplit(self._config.base_url)
        if not parts.hostname or parts.scheme not in ("http", "https"):
            raise ValueError("invalid Transmission endpoint")
        port = parts.port
        if port is None:
            port = 443 if parts.scheme == "https" else 80
        endpoint = (parts.scheme, parts.hostname, port, parts.path.rstrip("/") + self.RPC_PATH,
                    parts.query, parts.fragment)
        return hashlib.sha256(json.dumps(endpoint).encode()).hexdigest()

    @property
    def last_job_id(self):
        """Read or update this thread's most recent successful submission."""
        return getattr(self._added, "job_id", "")

    @last_job_id.setter
    def last_job_id(self, value):
        """Read or update this thread's most recent successful submission."""
        self._added.job_id = value

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _call(self, method: str, arguments: dict, *,
              _deadline: float | None = None) -> dict:
        """Issue one Transmission JSON-RPC request, handling the 409 session handshake."""
        url = self._config.base_url.rstrip("/") + self.RPC_PATH
        payload = json.dumps({"method": method, "arguments": arguments})
        auth = ((self._config.username, self._config.password)
                if self._config.username else None)
        for attempt in range(2):
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return {}
            headers = {"Content-Type": "application/json"}
            if self._session_id:
                headers[self.SESSION_HEADER] = self._session_id
            response = self._session.post(
                url, data=payload, headers=headers, auth=auth,
                timeout=req_timeout)
            if getattr(response, "status_code", 200) == 409 and attempt == 0:
                self._session_id = response.headers.get(self.SESSION_HEADER, "")
                continue
            status = int(getattr(response, "status_code", 200) or 200)
            if status >= 400:
                # requests' own HTTPError message carries the URL, and a
                # configured URL may embed Basic Auth credentials. Report only
                # the RPC method and the status.
                import requests as _requests
                raise _requests.HTTPError(
                    f"Transmission RPC {method} failed with HTTP {status}",
                    response=None)
            try:
                return response.json() or {}
            except Exception:
                return {}
        return {}

    def _get_rpc_version(self, *, refresh=False) -> int:
        """Cache successful capability discovery for version-aware labelling."""
        with self._rpc_version_lock:
            if refresh or self._rpc_version is None:
                body = self._call("session-get", {})
                settings = body.get("arguments") or {}
                version = settings.get("rpc-version")
                if body.get("result") != "success" or type(version) is not int or version < 1:
                    raise RuntimeError("could not discover Transmission RPC version")
                self._default_download_dir = settings.get("download-dir", "")
                self._rpc_version = version
            return self._rpc_version

    def reachable(self) -> bool:
        """Probe current RPC availability and refresh its capabilities."""
        if not self.configured:
            return False
        try:
            self._get_rpc_version(refresh=True)
            return True
        except Exception as exc:
            log.warning("%s unreachable: %s", self.name, type(exc).__name__)
            return False

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            category: str | None = None) -> bool:
        """Add a torrent, or attach an unowned magnet without moving its files."""
        return self._add({"filename": magnet_or_url}, save_path=save_path, category=category)

    def add_torrent_file(self, torrent: bytes, *, save_path: str | None = None,
                         category: str | None = None) -> bool:
        """Upload locally resolved metainfo without sharing the indexer URL."""
        return self._add({"metainfo": base64.b64encode(torrent).decode("ascii")},
                         save_path=save_path, category=category)

    def _add(self, arguments: dict, *, save_path=None, category=None) -> bool:
        """Serialize attachment with other submissions through this client."""
        with self._selection_lock:
            return self._add_locked(arguments, save_path=save_path, category=category)

    def _add_locked(self, arguments: dict, *, save_path=None, category=None) -> bool:
        """Submit once, verifying legacy labels and duplicate attachment."""
        self.last_job_id = ""
        category = self._config.category if category is None else category
        destination = save_path or self._config.save_path
        if destination:
            arguments["download-dir"] = destination
        try:
            version = self._get_rpc_version() if category else None
            if version is not None:
                if version < 16:
                    raise RuntimeError("configured labels require Transmission RPC 16 or later")
                if version >= 17:
                    arguments["labels"] = [category]
            body = self._call("torrent-add", arguments)
            if body.get("result") != "success":
                return False
            added = body.get("arguments", {})
            job = added.get("torrent-added") or added.get("torrent-duplicate") or {}
            identity = str(job.get("hashString") or "").lower()
            if not identity:
                return False
            # Torrents this client added for ROMarr whose RPC 16 label step
            # failed afterwards. A retry gets `torrent-duplicate` for them, and
            # finishing the label is the only way to recover the grab.
            pending = self._pending_labels
            retry = pending.get(identity)
            if added.get("torrent-duplicate") and retry:
                if (retry[:2] != (category, destination)
                        or not self._recover_v16_label(identity, category, retry[2])):
                    return False
                pending.pop(identity, None)
            elif added.get("torrent-duplicate"):
                if not self._adopt_duplicate(arguments.get("filename", ""), identity, category):
                    return False
            elif version == 16:
                pending.pop(identity, None)
                try:
                    self._apply_v16_label(identity, category, destination)
                except Exception:
                    directory = destination or self._default_download_dir
                    if not directory:
                        rows = self._torrent_identity(identity)
                        directory = rows and rows[0].get("downloadDir")
                    if self._safe_download_directory(directory):
                        pending[identity] = (category, destination, directory)
                    raise
            self.last_job_id = identity
            return True
        except Exception as exc:
            log.warning("%s add failed; torrent left intact: %s", self.name, type(exc).__name__)
            return False

    def _recover_v16_label(self, identity, category, directory):
        """Verify pending ownership and directory before replacing any labels."""
        if identity in self.owned_torrents_provider() or identity in self.queued_torrents_provider():
            return False
        rows = self._torrent_identity(identity)
        if not rows or str(rows[0].get("downloadDir") or "").rstrip("/") != str(directory).rstrip("/"):
            return False
        labels = rows[0].get("labels", [])
        if not isinstance(labels, list) or any(label != category for label in labels):
            return False
        if not labels:
            self._apply_v16_label(identity, category, directory)
        return True

    def _apply_v16_label(self, identity, category, destination):
        """Label a just-added torrent on RPC 16 and confirm it is ours, or raise."""
        result = self._call("torrent-set", {"ids": [identity], "labels": [category]})
        if result.get("result") != "success":
            raise RuntimeError("could not apply the configured torrent label")
        rows = self._torrent_identity(identity)
        if (len(rows) != 1
                or category not in (rows[0].get("labels") or [])
                or not rows[0].get("downloadDir")
                or (destination and str(rows[0]["downloadDir"]).rstrip("/") != str(destination).rstrip("/"))):
            raise RuntimeError("torrent hash, label or download directory does not match ROMarr")

    def _torrent_identity(self, identity):
        """Inspect exactly one returned hash without trusting a display name."""
        body = self._call("torrent-get", {"ids": [identity],
                          "fields": ["hashString", "labels", "downloadDir"]})
        rows = (body.get("arguments") or {}).get("torrents") or []
        if (body.get("result") != "success" or len(rows) != 1
                or str(rows[0].get("hashString") or "").lower() != identity):
            return []
        return rows

    def _adopt_duplicate(self, magnet, identity, category):
        """Claim an unowned magnet, preserving its directory and unrelated labels."""
        from .retained_collection import magnet_hash

        if not category or not str(magnet).startswith("magnet:") or magnet_hash(magnet) != identity:
            return False
        if identity in self.owned_torrents_provider() or identity in self.queued_torrents_provider():
            return False
        rows = self._torrent_identity(identity)
        if not rows or not self._safe_download_directory(rows[0].get("downloadDir")):
            return False
        original = rows[0]
        labels = original.get("labels") or []
        if (not isinstance(labels, list) or any(not isinstance(label, str) for label in labels)
                or any(label in (category, self._config.category) or label.startswith("romarr-") for label in labels)):
            return False
        try:
            result = self._call("torrent-set", {"ids": [identity], "labels": labels + [category]})
            verified = self._torrent_identity(identity)
            if (result.get("result") == "success" and verified
                    and set(verified[0].get("labels") or []) == set(labels + [category])
                    and verified[0].get("downloadDir") == original["downloadDir"]):
                return True
        except Exception:
            pass
        try:
            current = self._torrent_identity(identity)
            if current:
                restored = [label for label in current[0].get("labels", []) if label != category]
                result = self._call("torrent-set", {"ids": [identity], "labels": restored})
                if result.get("result") != "success":
                    log.warning("%s duplicate label rollback failed", self.name)
        except Exception:
            log.warning("%s duplicate label rollback failed", self.name)
        return False

    def torrents(self, *, category: str | None = None) -> list[dict]:
        """Read torrent state and safe payload paths for the selected category."""
        category = self._config.category if category is None else category
        body = self._call("torrent-get", {"fields": ["hashString", "name", "downloadDir",
                          "labels", "status", "totalSize", "pieceSize", "percentDone",
                          "files", "metadataPercentComplete", "leftUntilDone",
                          "rateDownload"]})
        if body.get("result") != "success":
            raise RuntimeError("Transmission could not list torrents")
        states = {0: "pausedDL", 1: "queuedDL", 2: "checkingDL", 3: "queuedDL",
                  4: "downloading", 5: "queuedUP", 6: "uploading"}
        return [{"hash": str(row.get("hashString") or "").lower(),
                 "name": row.get("name", ""), "save_path": row.get("downloadDir", ""),
                 "state": states.get(row.get("status"), "unknown"),
                 "size": row.get("totalSize", 0), "piece_size": row.get("pieceSize", 0),
                 "progress": row.get("percentDone", 0),
                 # The stall sweep retires a download that reports neither a
                 # rate nor seeds; a trickling torrent must not look idle.
                 "dlspeed": int(row.get("rateDownload") or 0),
                 "payload_complete": self._payload_complete(row),
                 "content_path": self._content_path(row),
                 "member_paths": self._member_paths(row),
                 "labels": row.get("labels") or [],
                 "category": category if category in row.get("labels", []) else ""}
                for row in body.get("arguments", {}).get("torrents", [])]

    def pause_torrent(self, torrent_hash: str) -> bool:
        """Wait for the daemon to confirm the torrent has stopped."""
        if self._call("torrent-stop", {"ids": [torrent_hash]}).get("result") != "success":
            return False
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            body = self._call("torrent-get", {"ids": [torrent_hash], "fields": ["hashString", "status"]},
                              _deadline=deadline)
            rows = body.get("arguments", {}).get("torrents", [])
            if (body.get("result") == "success" and len(rows) == 1
                    and str(rows[0].get("hashString") or "").lower() == torrent_hash.lower()
                    and rows[0].get("status") == 0):
                return True
            time.sleep(0.1)
        return False

    def resume_torrent(self, torrent_hash: str) -> bool:
        """Resume the torrent without changing its selection."""
        return self._call("torrent-start", {"ids": [torrent_hash]}).get("result") == "success"

    def torrent_files(self, torrent_hash: str) -> list[dict]:
        """Read file identities, wanted flags and original native priorities."""
        body = self._call("torrent-get", {"ids": [torrent_hash],
                          "fields": ["hashString", "files", "fileStats"]})
        rows = body.get("arguments", {}).get("torrents", [])
        if (body.get("result") != "success" or len(rows) != 1
                or str(rows[0].get("hashString") or "").lower() != torrent_hash.lower()):
            raise RuntimeError("Transmission could not read the torrent files")
        files, stats = rows[0].get("files"), rows[0].get("fileStats")
        if not isinstance(files, list) or not isinstance(stats, list) or len(files) != len(stats):
            raise RuntimeError("Transmission returned an invalid torrent file list")
        out = []
        for index, (item, stat) in enumerate(zip(files, stats)):
            size = int(item["length"])
            completed = int(stat["bytesCompleted"])
            priority = {-1: 2, 0: 1, 1: 6}[int(stat["priority"])] if stat["wanted"] else 0
            out.append({"index": index, "name": item["name"], "size": size,
                        "progress": completed / size if size else 1.0,
                        "priority": priority, "native_priority": int(stat["priority"])})
        return out

    def set_file_priorities(self, torrent_hash: str, priorities: dict[int, int], *,
                            native_priorities: dict[int, int] | None = None) -> bool:
        """Apply wanted flags and native priorities in one RPC request."""
        values = {0: "files-unwanted", 1: "priority-normal", 2: "priority-low", 6: "priority-high"}
        if any(value not in values for value in priorities.values()):
            raise ValueError("Transmission cannot represent the requested file priority")
        args = {"ids": [torrent_hash]}
        for value, key in values.items():
            indexes = [index for index, priority in priorities.items() if priority == value]
            if indexes:
                args[key] = indexes
        wanted = [index for index, priority in priorities.items() if priority != 0]
        if wanted:
            args["files-wanted"] = wanted
        if native_priorities is not None:
            if any(value not in (-1, 0, 1) for value in native_priorities.values()):
                raise ValueError("invalid saved Transmission priority")
            for priority, key in ((-1, "priority-low"), (0, "priority-normal"), (1, "priority-high")):
                args.pop(key, None)
                indexes = [index for index, value in native_priorities.items() if value == priority]
                if indexes:
                    args[key] = indexes
        return self._call("torrent-set", args).get("result") == "success"

    @staticmethod
    def _safe_download_directory(directory):
        """Accept absolute remote paths without traversal or null characters."""
        if not isinstance(directory, str) or not directory or chr(0) in directory:
            return False
        parts = directory.replace("\\", "/").split("/")
        return (".." not in parts and (PurePosixPath(directory).is_absolute()
                or PureWindowsPath(directory).is_absolute()))

    @staticmethod
    def _payload_complete(torrent):
        """Check all file bytes independently of the selected files' progress."""
        if (torrent.get("status") in (1, 2) or torrent.get("metadataPercentComplete") != 1
                or torrent.get("percentDone") != 1 or torrent.get("leftUntilDone", 1) != 0
                or torrent.get("totalSize", 0) <= 0):
            return False
        entries = torrent.get("files") or []
        return bool(entries) and all(isinstance(entry, dict)
                and type(entry.get("length")) is int and entry["length"] >= 0
                and type(entry.get("bytesCompleted")) is int
                and entry["bytesCompleted"] == entry["length"] for entry in entries)

    @staticmethod
    def _member_paths(torrent) -> list[str]:
        """Absolute paths of the files this torrent itself reports.

        A multifile torrent's content path is its top folder, which can also
        hold files the torrent never delivered. Consumers that upload or
        import files restrict themselves to this list.
        """
        if not Transmission._content_path(torrent):
            return []
        raw = str(torrent.get("downloadDir") or "")
        separator = "\\" if ("\\" in raw and "/" not in raw) else "/"
        directory = raw.rstrip("/\\")
        return [directory + separator + str(entry.get("name") or "").replace("\\", "/").replace("/", separator)
                for entry in torrent.get("files") or []]

    @staticmethod
    def _content_path(torrent):
        """Resolve a complete torrent's payload without returning a shared root."""
        directory = torrent.get("downloadDir")
        if not Transmission._safe_download_directory(directory) or not Transmission._payload_complete(torrent):
            return ""
        files = [str(entry.get("name") or "").replace("\\", "/").split("/")
                 for entry in torrent.get("files") or []]
        if not files or any(part in ("", ".", "..") or ":" in part or chr(0) in part
                            for path in files for part in path):
            return ""
        if len(files) == 1:
            relative = "/".join(files[0])
        else:
            root = files[0][0]
            if not all(len(path) > 1 and path[0] == root for path in files):
                # Never point the importer at a shared downloads folder.
                return ""
            relative = root
        separator = "\\" if ("\\" in directory and "/" not in directory) else "/"
        return directory.rstrip("/\\") + separator + relative.replace("/", separator)

    def completed(self, timeout: float | None = None) -> list[dict]:
        """List complete categorized downloads and exact legacy queue matches."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        body = self._call("torrent-get", {"fields": [
            "name", "hashString", "downloadDir", "percentDone",
            "metadataPercentComplete", "files", "labels",
            "leftUntilDone", "totalSize", "status",
        ]}, _deadline=deadline)
        if body.get("result") != "success":
            raise RuntimeError("Transmission could not list completed downloads")

        category = self._config.category
        queued = self.queued_torrents_provider()
        completed = []
        for torrent in (body.get("arguments") or {}).get("torrents") or []:
            info_hash = str(torrent.get("hashString") or "").lower()
            labels = torrent.get("labels") or []
            if not info_hash or "romarr-soundtracks" in labels:
                continue
            if labels and category and category not in labels:
                continue
            if not labels and queued.get(info_hash) != 1:
                continue
            content_path = self._content_path(torrent)
            if not content_path:
                continue
            completed.append({
                "id": info_hash, "hash": info_hash, "name": torrent.get("name") or "",
                "save_path": torrent["downloadDir"],
                "content_path": content_path,
                "member_paths": self._member_paths(torrent),
                "category": category if category in labels else "",
            })
            if not labels:
                completed[-1]["_romarr_exact_torrent_owner"] = True
        return completed

    def _read_progress(self, *, deadline: float | None = None, rich: bool = False) -> dict[str, dict]:
        import math

        if deadline is None:
            deadline = time.monotonic() + 2
        fields = ["hashString", "labels", "percentDone", "eta", "rateDownload", "status"]
        if rich:
            fields = ["hashString", "name", "labels", "percentDone", "eta",
                      "rateDownload", "status", "totalSize", "haveValid"]
        body = self._call("torrent-get", {"fields": fields}, _deadline=deadline)
        if body.get("result") != "success":
            if rich:
                res = _without_url_secrets(str(body.get("result") or "unavailable"))[:120]
                raise RuntimeError(f"Transmission RPC failed: {res}")
            return {}
        states = {0: "pausedDL", 1: "queuedDL", 2: "checkingDL", 3: "queuedDL",
                  4: "downloading", 5: "queuedUP", 6: "uploading"}
        queued = self.queued_torrents_provider()
        out = {}
        for row in ((body.get("arguments") or {}).get("torrents") or [])[:10000]:
            if not isinstance(row, dict):
                continue
            identity = str(row.get("hashString") or "").lower()
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", identity):
                continue
            labels = row.get("labels") or []
            if labels and ("romarr-soundtracks" in labels or
                           (self._config.category and self._config.category not in labels)):
                continue
            if not labels and queued.get(identity) != 1:
                continue
            try:
                percent, eta, speed = (float(row.get(key, default)) for key, default in
                                       (("percentDone", 0), ("eta", -1), ("rateDownload", 0)))
                if not all(math.isfinite(value) for value in (percent, eta, speed)):
                    continue
            except (ValueError, TypeError, OverflowError):
                continue
            item = {
                "progress": round(max(0, min(1, percent)) * 100, 1),
                "eta": int(eta) if 0 <= eta < 8640000 else None,
                "speed": max(0, int(speed)),
                "dl_state": states.get(row.get("status"), "unknown"),
            }
            if rich:
                total = int(row.get("totalSize") or 0)
                done = int(row.get("haveValid") or 0)
                item["name"] = str(row.get("name") or "")[:240]
                item["hash"] = identity
                item["size"] = total if total > 0 else None
                item["downloaded"] = done if total > 0 else None
            if not labels:
                item["_romarr_exact_torrent_owner"] = True
            out[identity] = item
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read category-scoped progress within the queue's shared deadline."""
        return self._read_progress(deadline=deadline, rich=False)

    def monitor_jobs(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Rich Transmission torrent progress with names and sizes for the dashboard monitor."""
        return self._read_progress(deadline=deadline, rich=True)

class Vuze(Transmission):
    """Vuze, which is Transmission's RPC wearing a different badge.

    Vuze has no remote protocol of its own worth writing a client for: what it
    exposes is the Transmission RPC, served by the plugin of that name, right
    down to the 409 session handshake. So this IS the Transmission client with
    a different label -- the alternative is a second copy of that handshake,
    maintained separately and wrong six months later.

    Two things an operator has to know, which is why the type exists at all
    rather than being a note telling them to pick Transmission: the plugin is
    not installed by default, and Vuze itself stopped being developed. BiglyBT
    is the fork that did not.
    """

    name = "Vuze"


class BiglyBT(Vuze):
    """BiglyBT: the maintained fork of Vuze, and the same RPC.

    Separate from Vuze only so the client list says what an operator actually
    runs. A status row reading "Vuze" against a BiglyBT install is the kind of
    small lie that costs somebody an hour when something else breaks.
    """

    name = "BiglyBT"


@dataclass
class DelugeConfig:
    base_url: str
    password: str = ""
    category: str = "romarr"
    save_path: str = ""
    timeout: int = 30


class Deluge:
    """Deluge's WebUI JSON-RPC, with both of its traps handled.

    **It refuses everything until `auth.login` succeeds**, and answers an
    unauthenticated call with an ordinary-looking JSON error rather than a
    401 -- so a client that does not log in looks like one talking to a broken
    daemon.

    **The WebUI is a separate process from the daemon.** A freshly started
    WebUI is attached to nothing: `auth.login` succeeds, every later call
    returns cheerfully, and no torrent appears anywhere. `web.connect` against
    the first known host is what attaches it.
    """

    protocol = "torrent"
    name = "Deluge"
    RPC_PATH = "/json"
    supports_torrent_file = True

    def __init__(self, config, session=None):
        self._config = config
        self._session = session or requests.Session()
        self._id = 0
        self.last_job_id = ""
        self.last_error = ""

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _call(self, method: str, params: list, *, _timeout: float | None = None,
              _deadline: float | None = None) -> dict:
        """One RPC. `_deadline` is a monotonic time that several calls share;
        once it has passed nothing is sent and `requests.Timeout` is raised."""
        if _deadline is not None:
            _timeout = _deadline - time.monotonic()
            if _timeout <= 0:
                raise requests.Timeout("out of time for Deluge")
        self._id += 1
        url = self._config.base_url.rstrip("/") + self.RPC_PATH
        req_timeout = (self._config.timeout if _timeout is None
                       else max(0.01, min(float(self._config.timeout or 30), float(_timeout))))
        response = self._session.post(
            url,
            data=json.dumps({"method": method, "params": params, "id": self._id}),
            headers={"Content-Type": "application/json"},
            timeout=req_timeout)
        try:
            return response.json() or {}
        except Exception:
            return {}

    def _ready(self, *, _timeout: float | None = None, _deadline: float | None = None) -> bool:
        limit = {"_timeout": _timeout} if _deadline is None else {"_deadline": _deadline}
        if not self._call("auth.login", [self._config.password], **limit).get("result"):
            self.last_error = "Deluge rejected the WebUI password"
            log.warning("Deluge rejected the WebUI password")
            return False
        if self._call("web.connected", [], **limit).get("result"):
            return True
        hosts = self._call("web.get_hosts", [], **limit).get("result") or []
        if not hosts:
            self.last_error = "Deluge WebUI is not attached to a daemon"
            log.warning("Deluge WebUI is not attached to a daemon and knows "
                        "no hosts to attach to")
            return False
        return bool(self._call("web.connect", [hosts[0][0]], **limit).get("result", True))

    def reachable(self) -> bool:
        try:
            return self._ready()
        except Exception as exc:
            log.warning("Deluge unreachable: %s", exc)
            return False

    def _apply_label(self, torrent_hash: str) -> None:
        if not self._config.category or not torrent_hash:
            return
        # Best effort: the Label plugin may not be enabled, and a missing
        # label is no reason to call a successful add a failure. When the
        # plugin is enabled but the label has not been created yet, Deluge
        # returns an Unknown Label error; creating it once and retrying makes
        # a fresh Deluge install work out of the box.
        reply = self._call("label.set_torrent", [torrent_hash, self._config.category])
        err = str((reply.get("error") or {}).get("message") or "")
        if "unknown label" in err.lower():
            self._call("label.add", [self._config.category])
            self._call("label.set_torrent", [torrent_hash, self._config.category])

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        self.last_job_id = ""
        self.last_error = ""
        try:
            if not self._ready():
                return False
            dest = save_path or getattr(self._config, "save_path", "")
            options = {"download_location": dest} if dest else {}
            target = str(magnet_or_url or "").strip()
            method = ("core.add_torrent_url"
                      if target.lower().startswith(("http://", "https://"))
                      else "core.add_torrent_magnet")
            body = self._call(method, [target, options])
            if body.get("error") or not body.get("result"):
                err_msg = str((body.get("error") or {}).get("message") or body.get("error") or "refused")
                self.last_error = f"Deluge refused the torrent: {err_msg}"
                log.warning("Deluge refused the torrent: %s", body.get("error"))
                return False
            self.last_job_id = str(body.get("result") or "").lower()
            self._apply_label(str(body.get("result") or ""))
            return True
        except Exception as exc:
            self.last_error = f"Deluge add failed: {exc}"
            log.warning("Deluge add failed: %s", exc)
            return False

    def add_torrent_file(self, torrent: bytes, *, save_path: str | None = None) -> bool:
        """Upload locally fetched .torrent bytes via core.add_torrent_file."""
        self.last_job_id = ""
        self.last_error = ""
        if not torrent:
            return False
        try:
            if not self._ready():
                return False
            dest = save_path or getattr(self._config, "save_path", "")
            options = {"download_location": dest} if dest else {}
            encoded = base64.b64encode(torrent).decode("ascii")
            body = self._call("core.add_torrent_file", ["romarr.torrent", encoded, options])
            if body.get("error") or not body.get("result"):
                err_msg = str((body.get("error") or {}).get("message") or body.get("error") or "refused")
                self.last_error = f"Deluge refused the torrent file: {err_msg}"
                log.warning("Deluge refused the torrent file: %s", body.get("error"))
                return False
            self.last_job_id = str(body.get("result") or "").lower()
            self._apply_label(str(body.get("result") or ""))
            return True
        except Exception as exc:
            self.last_error = f"Deluge add_torrent_file failed: {exc}"
            log.warning("Deluge add_torrent_file failed: %s", exc)
            return False

    @staticmethod
    def _content_path(row: dict) -> str:
        save_dir = str(row.get("save_path") or "").strip()
        if not save_dir or chr(0) in save_dir:
            return ""
        sep = "\\" if ("\\" in save_dir and "/" not in save_dir) else "/"
        base = save_dir.rstrip("/\\")
        files = row.get("files") or []
        if isinstance(files, list) and files:
            parts_list = [str(f.get("path") or "").replace("\\", "/").strip("/").split("/")
                          for f in files if isinstance(f, dict) and f.get("path")]
            if parts_list and not any(p in ("", ".", "..") or ":" in p or chr(0) in p
                                      for parts in parts_list for p in parts):
                if len(parts_list) == 1:
                    rel = "/".join(parts_list[0])
                else:
                    root = parts_list[0][0]
                    rel = root if all(len(p) > 1 and p[0] == root for p in parts_list) else ""
                if rel:
                    return base + sep + rel.replace("/", sep)
        name = str(row.get("name") or "").strip().replace("\\", "/")
        if not name or "/" in name or name in (".", "..") or ":" in name or chr(0) in name:
            return ""
        return base + sep + name

    #: Deluge's states in the words the queue page knows.
    _QUEUE_STATES = {"downloading": "downloading", "allocating": "downloading",
                     "queued": "queuedDL", "paused": "pausedDL", "checking": "checkingDL",
                     "moving": "downloaded", "seeding": "downloaded", "error": "error"}

    def active_downloads(self) -> list[dict]:
        """Every torrent as the stall check reads it, in qBittorrent's words.

        Raises when Deluge does not answer: an empty list would say that none
        of its torrents exist, and each one past the stall timeout would be
        blocklisted while it was still downloading.
        """
        if not self._ready():
            raise RuntimeError(self.last_error or "Deluge is not ready")
        torrents = self._call("core.get_torrents_status", [
            {}, ["name", "state", "progress", "download_payload_rate", "num_seeds"]]).get("result")
        if not isinstance(torrents, dict):
            raise RuntimeError("Deluge did not list its torrents")
        return [{
            "id": str(raw_hash).strip().lower(), "hash": str(raw_hash).strip().lower(),
            "name": str(row.get("name") or ""),
            "progress": float(row.get("progress") or 0) / 100,
            "dlspeed": int(row.get("download_payload_rate") or 0),
            # Connected seeds, and never the -1 Deluge gives for "not known".
            "num_seeds": max(0, int(row.get("num_seeds") or 0)),
            "state": self._QUEUE_STATES.get(str(row.get("state") or "").lower(), "unknown"),
        } for raw_hash, row in torrents.items() if isinstance(row, dict)]

    def _read_progress(self, *, deadline: float | None = None, rich: bool = False) -> dict[str, dict]:
        import math

        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        fields = ["state", "progress", "eta", "download_payload_rate", "label", "message"]
        if rich:
            fields = ["name", "state", "progress", "eta", "download_payload_rate",
                      "total_size", "total_done", "label", "message"]

        def read() -> dict | None:
            """Every torrent's status, or None when Deluge did not give it."""
            result = self._call(
                "core.get_torrents_status",
                [{}, fields],
                _deadline=deadline).get("result")
            return result if isinstance(result, dict) else None

        # The login lasts, so sign in again only when Deluge wants it.
        torrents = read()
        if torrents is None:
            if not self._ready(_deadline=deadline):
                if rich:
                    raise RuntimeError("Deluge authentication failed")
                return {}
            torrents = read()
            if torrents is None:
                if rich:
                    raise RuntimeError("Deluge could not list torrents")
                return {}
        category = (self._config.category or "").strip()
        out = {}
        for raw_hash, row in list(torrents.items())[:10000]:
            if not isinstance(row, dict):
                continue
            label = str(row.get("label") or "").strip()
            if label == "romarr-soundtracks" or (label and category and label != category):
                continue
            try:
                percent, eta, speed = (float(row.get(key) or 0) for key in
                                       ("progress", "eta", "download_payload_rate"))
            except (ValueError, TypeError, OverflowError):
                continue
            if not all(math.isfinite(value) for value in (percent, eta, speed)):
                continue
            state = self._QUEUE_STATES.get(str(row.get("state") or "").lower(), "unknown")
            if percent >= 100 and state in ("queuedDL", "pausedDL"):
                state = "downloaded"
            h = str(raw_hash).strip().lower()
            item = {
                "progress": round(max(0, min(100, percent)), 1),
                # Deluge answers 0 for "no idea".
                "eta": int(eta) if 0 < eta < 8640000 else None,
                "speed": max(0, int(speed)),
                "dl_state": state,
                "dl_detail": _without_url_secrets(str(row.get("message") or ""))[:300]
                if state == "error" else "",
            }
            if rich:
                total = int(row.get("total_size") or 0)
                done = int(row.get("total_done") or 0)
                item["name"] = str(row.get("name") or "")[:240]
                item["hash"] = h
                item["size"] = total if total > 0 else None
                item["downloaded"] = done if total > 0 else None
            out[h] = item
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read progress of our torrents within the queue's shared deadline.

        Raises `requests.Timeout` when the time runs out between two calls.
        """
        return self._read_progress(deadline=deadline, rich=False)

    def monitor_jobs(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Rich Deluge progress with names and sizes for the dashboard monitor."""
        return self._read_progress(deadline=deadline, rich=True)

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished torrents from Deluge, filtered by label when the Label plugin is active."""
        if not self.configured:
            return []
        try:
            if not self._ready(_timeout=timeout):
                return []
            body = self._call(
                "core.get_torrents_status",
                [{}, ["name", "save_path", "state", "progress", "is_finished", "label", "files"]],
                _timeout=timeout,
            )
        except Exception as exc:
            log.warning("Deluge completed query failed: %s", exc)
            return []
        torrents = body.get("result")
        if not isinstance(torrents, dict):
            return []
        category = (self._config.category or "").strip()
        out = []
        for raw_hash, row in torrents.items():
            if not isinstance(row, dict):
                continue
            info_hash = str(raw_hash or "").strip().lower()
            label = str(row.get("label") or "").strip()
            if label == "romarr-soundtracks":
                continue
            if label and category and label != category:
                continue
            done = (bool(row.get("is_finished"))
                    or float(row.get("progress") or 0) >= 100.0
                    or str(row.get("state") or "").lower() == "seeding")
            if not done:
                continue
            content_path = self._content_path(row)
            if not content_path:
                continue
            out.append({
                "id": info_hash,
                "hash": info_hash,
                "name": str(row.get("name") or ""),
                "save_path": str(row.get("save_path") or ""),
                "content_path": content_path,
                "category": label or category,
                "state": "done",
            })
        return out


@dataclass
class RtorrentConfig:
    base_url: str            # http(s)://host:port/RPC2, usually behind a web server
    category: str = "romarr"
    timeout: int = 30


class Rtorrent:
    """rTorrent over XML-RPC, both command dialects handled.

    rTorrent renamed its whole command set around 0.9: `load_start` became
    `load.start` and grew a leading target argument. A client that speaks
    only one dialect looks broken against exactly half the installs, so this
    one tries the modern call and falls back on a Fault.

    Basic auth travels in the URL (http://user:pass@host/RPC2), which is how
    the reverse proxies in front of rTorrent expect it. Digest-only proxies
    are not supported -- say so rather than fail mysteriously.
    """

    protocol = "torrent"
    name = "rTorrent"

    def __init__(self, config: RtorrentConfig, proxy=None):
        """Initialize the rTorrent client with its configuration and optional proxy."""
        self._config = config
        self._proxy = proxy  # tests inject one; live use builds lazily
        self._injected_proxy = proxy is not None

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    @staticmethod
    def _build_proxy(base_url: str, timeout: float):
        """Build an XML-RPC ServerProxy enforcing `timeout` on sockets."""
        import xmlrpc.client

        is_https = str(base_url).lower().startswith("https://")
        base_cls = xmlrpc.client.SafeTransport if is_https else xmlrpc.client.Transport

        class _TimeoutTransport(base_cls):
            """XML-RPC transport applying an explicit per-request timeout."""

            def make_connection(self, host):
                """Return a connection whose timeout matches the configured cap."""
                conn = super().make_connection(host)
                conn.timeout = timeout
                return conn

        return xmlrpc.client.ServerProxy(
            base_url, transport=_TimeoutTransport(), allow_none=True)

    def _server(self, *, timeout: float | None = None):
        """Return the active XML-RPC proxy or build one bounded by `timeout`."""
        if self._injected_proxy:
            return self._proxy
        if timeout is not None:
            eff_timeout = max(0.01, min(float(self._config.timeout or 30), float(timeout)))
            return self._build_proxy(self._config.base_url, eff_timeout)
        if self._proxy is None:
            self._proxy = self._build_proxy(
                self._config.base_url, float(self._config.timeout or 30))
        return self._proxy

    def reachable(self) -> bool:
        if not self.configured:
            return False
        try:
            return bool(self._server().system.client_version())
        except Exception as exc:
            log.warning("rTorrent unreachable: %s", exc.__class__.__name__)
            return False

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        label = self._config.category
        commands = [f"d.custom1.set={label}"] if label else []
        server = self._server()
        try:
            try:
                server.load.start("", magnet_or_url, *commands)
            except Exception:
                # The pre-0.9 dialect: no target argument, underscores.
                server.load_start(magnet_or_url, *commands)
            return True
        except Exception as exc:
            log.warning("rTorrent refused the torrent: %s", exc)
            return False

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished downloads carrying our label, shaped like qBittorrent's."""
        if not self.configured:
            return []
        if timeout is not None and float(timeout) <= 0:
            return []
        try:
            rows = self._server(timeout=timeout).d.multicall2(
                "", "main", "d.name=", "d.complete=", "d.directory=",
                "d.custom1=")
        except Exception as exc:
            log.warning("rTorrent list failed: %s", exc.__class__.__name__)
            return []
        out = []
        for row in rows or []:
            try:
                name, complete, directory, label = row
            except (TypeError, ValueError):
                continue
            if self._config.category and label != self._config.category:
                continue
            if not int(complete or 0):
                continue
            out.append({"name": str(name), "content_path": str(directory),
                        "save_path": str(directory), "state": "complete"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read rTorrent download progress for our category within `deadline`."""
        if not self.configured:
            return {}
        req_timeout = _bounded_timeout(self._config.timeout, deadline)
        if req_timeout is None:
            return {}
        try:
            rows = self._server(timeout=req_timeout).d.multicall2(
                "", "main", "d.hash=", "d.name=", "d.complete=", "d.size_bytes=",
                "d.bytes_done=", "d.down.rate=", "d.is_active=", "d.custom1=", "d.message=")
        except Exception:
            return {}
        out: dict[str, dict] = {}
        for row in (rows or [])[:10000]:
            try:
                raw_hash, name, complete, total, done, speed, active, label, msg = row
            except (TypeError, ValueError):
                continue
            if self._config.category and str(label or "") != self._config.category:
                continue
            h = str(raw_hash or "").strip().lower()
            if not h:
                continue
            total_i = max(0, int(total or 0))
            done_i = max(0, int(done or 0))
            speed_i = max(0, int(speed or 0))
            is_done = bool(int(complete or 0))
            pct = 100.0 if is_done else (round(max(0.0, min(100.0, (done_i / total_i) * 100.0)), 1) if total_i > 0 else 0.0)
            eta = int((total_i - done_i) / speed_i) if (not is_done and speed_i > 0 and total_i > done_i) else None
            if is_done:
                dl_state = "downloaded"
            elif int(active or 0):
                dl_state = "downloading" if speed_i > 0 else "stalledDL"
            else:
                dl_state = "pausedDL"
            out[h] = {
                "name": str(name or "")[:240],
                "hash": h,
                "progress": pct,
                "eta": eta if eta and 0 < eta < 8640000 else None,
                "speed": speed_i,
                "size": total_i if total_i > 0 else None,
                "downloaded": done_i if total_i > 0 else None,
                "dl_state": dl_state,
                "dl_detail": _without_url_secrets(str(msg or ""))[:300],
            }
        return out


@dataclass(frozen=True)
class SynologyConfig:
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"     # kept for the shared form; DS has no labels
    timeout: int = 30


class SynologyDownloadStation:
    """Synology's Download Station, sid-auth and all.

    Every call needs a session id from auth.cgi first, and the sid expires
    without saying when -- so any call that comes back with Synology's
    not-logged-in codes (105, 106, 119) is retried once behind a fresh
    login rather than reported as a failure.
    """

    protocol = "torrent"
    name = "Download Station"

    #: Synology error codes that mean "your sid is stale", not "you failed".
    _RELOGIN = {105, 106, 119}

    def __init__(self, config: SynologyConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._sid = ""
        self.last_job_id = ""

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.username)

    def _login(self, *, _deadline: float | None = None) -> bool:
        """Obtain a Download Station session id, honoring any probe deadline."""
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return False
        url = f"{self._config.base_url.rstrip('/')}/webapi/auth.cgi"
        try:
            response = self._session.get(url, params={
                "api": "SYNO.API.Auth", "version": "3", "method": "login",
                "account": self._config.username,
                "passwd": self._config.password,
                "session": "DownloadStation", "format": "sid",
            }, timeout=req_timeout)
            body = response.json()
        except (requests.RequestException, ValueError) as err:
            log.warning("Download Station login failed: %s", err.__class__.__name__)
            return False
        self._sid = ((body.get("data") or {}).get("sid") or "") if body.get("success") else ""
        if not self._sid:
            log.warning("Download Station rejected the credentials (code %s)",
                        (body.get("error") or {}).get("code"))
        return bool(self._sid)

    def _call(self, method: str, extra: dict | None = None, *,
              _deadline: float | None = None) -> dict:
        """Call a Download Station task API method, retrying stale session ids once."""
        url = f"{self._config.base_url.rstrip('/')}/webapi/DownloadStation/task.cgi"
        for attempt in range(2):
            if not self._sid and not self._login(_deadline=_deadline):
                return {}
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return {}
            params = {"api": "SYNO.DownloadStation.Task", "version": "1",
                      "method": method, "_sid": self._sid, **(extra or {})}
            try:
                body = self._session.get(url, params=params,
                                         timeout=req_timeout).json()
            except (requests.RequestException, ValueError) as err:
                log.warning("Download Station %s failed: %s", method,
                            err.__class__.__name__)
                return {}
            code = (body.get("error") or {}).get("code")
            if not body.get("success") and code in self._RELOGIN and attempt == 0:
                self._sid = ""
                continue
            return body
        return {}

    def reachable(self) -> bool:
        return bool(self.configured and (self._sid or self._login()))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        self.last_job_id = ""
        if not self.configured:
            return False
        extra = {"uri": magnet_or_url}
        if save_path:
            extra["destination"] = save_path
        body = self._call("create", extra)
        if not body.get("success"):
            log.warning("Download Station rejected the task (code %s)",
                        (body.get("error") or {}).get("code"))
            return False
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        task_id = data.get("id") or data.get("task_id")
        if task_id:
            self.last_job_id = str(task_id).strip()
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Download Station tasks, bounded by `timeout`."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        body = self._call("list", {"additional": "detail"}, _deadline=deadline)
        tasks = ((body.get("data") or {}).get("tasks") or [])
        out = []
        for task in tasks:
            if str(task.get("status")) != "finished":
                continue
            title = task.get("title", "")
            destination = (((task.get("additional") or {}).get("detail") or {})
                           .get("destination") or "")
            path = f"{destination}/{title}" if destination else title
            out.append({"name": title, "content_path": path,
                        "save_path": destination, "state": "finished"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read Synology Download Station task progress within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        body = self._call("list", {"additional": "detail,transfer"}, _deadline=deadline)
        state_map = {
            "waiting": "queuedDL", "downloading": "downloading", "paused": "pausedDL",
            "finishing": "unpacking", "finished": "downloaded", "hash_checking": "checkingDL",
            "seeding": "uploading", "filehosting_waiting": "queuedDL",
            "extracting": "unpacking", "error": "error",
        }
        out: dict[str, dict] = {}
        for task in ((body.get("data") or {}).get("tasks") or [])[:500]:
            if not isinstance(task, dict):
                continue
            ident = str(task.get("id") or task.get("title") or "").strip()
            if not ident:
                continue
            transfer = (task.get("additional") or {}).get("transfer") or {}
            total = max(0, int(task.get("size") or 0))
            done = max(0, int(transfer.get("size_downloaded") or 0))
            speed = max(0, int(transfer.get("speed_download") or 0))
            raw_status = str(task.get("status") or "").lower()
            pct = 100.0 if raw_status in ("finished", "seeding") else (
                round(max(0.0, min(100.0, (done / total) * 100.0)), 1) if total > 0 else 0.0
            )
            eta = int((total - done) / speed) if (speed > 0 and total > done) else None
            out[ident] = {
                "name": str(task.get("title") or ident)[:240],
                "progress": pct,
                "eta": eta if eta and 0 < eta < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": state_map.get(raw_status, "unknown"),
                "_romarr_exact_title": True,
            }
        return out


@dataclass(frozen=True)
class Aria2Config:
    base_url: str
    secret: str = ""
    save_path: str = ""
    category: str = ""       # aria2 has no labels; carried for the status row
    timeout: int = 30


class Aria2:
    """aria2 over JSON-RPC, with the two things that trip every client.

    **The RPC secret is a positional argument, not a header.** It is the first
    parameter of every call and it is spelled `token:<secret>`. Sent as a
    header, a query parameter or a bare string it is simply not seen, and the
    daemon answers "Unauthorized" while working perfectly.

    **A magnet finishes twice.** aria2 downloads the metadata as a download of
    its own, so the gid `add` returns completes in a second and the transfer
    anybody cares about is a different one, linked by `followedBy`. Following
    the returned gid therefore reports a finished download containing one
    .torrent file. `completed` reads the stopped list instead and drops the
    metadata rows.
    """

    protocol = "torrent"
    name = "aria2"
    RPC_PATH = "/jsonrpc"

    def __init__(self, config: Aria2Config,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _rpc(self, method: str, params: list | None = None, *,
             _timeout: float | None = None):
        """Send one aria2 JSON-RPC request with optional timeout bound."""
        if _timeout is not None and float(_timeout) <= 0:
            return None
        req_timeout = (self._config.timeout if _timeout is None
                       else max(0.01, min(float(self._config.timeout), float(_timeout))))
        url = self._config.base_url.rstrip("/") + self.RPC_PATH
        args = list(params or [])
        if self._config.secret:
            args.insert(0, f"token:{self._config.secret}")
        try:
            response = self._session.post(
                url, json={"jsonrpc": "2.0", "id": "romarr",
                           "method": method, "params": args},
                timeout=req_timeout)
            response.raise_for_status()
            body = response.json() or {}
        except (requests.RequestException, ValueError) as err:
            log.warning("aria2 %s failed: %s", method, err.__class__.__name__)
            return None
        if body.get("error"):
            log.warning("aria2 refused %s: %s", method,
                        (body.get("error") or {}).get("message"))
            return None
        return body.get("result")

    def reachable(self) -> bool:
        if not self.configured:
            return False
        return bool((self._rpc("aria2.getVersion") or {}).get("version"))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        options = {}
        target = save_path or self._config.save_path
        if target:
            options["dir"] = target
        # The URI list is a list even for one URI, and the options object has
        # to come after it -- aria2 reads its parameters by position.
        return bool(self._rpc("aria2.addUri", [[magnet_or_url], options]))

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished aria2 downloads, bounded by `timeout`."""
        if not self.configured:
            return []
        rows = self._rpc("aria2.tellStopped", [0, 1000], _timeout=timeout) or []
        out = []
        for row in rows:
            if not isinstance(row, dict) or row.get("status") != "complete":
                continue
            if row.get("followedBy"):
                # A metadata-only download. Its "file" is the .torrent aria2
                # just fetched, and importing that would import nothing.
                continue
            directory = row.get("dir") or ""
            name = (((row.get("bittorrent") or {}).get("info") or {})
                    .get("name") or "")
            files = row.get("files") or []
            if not name and files:
                # A plain HTTP download has no bittorrent block; its name is
                # the file it wrote.
                name = os.path.basename(str(files[0].get("path") or ""))
            if not name:
                continue
            out.append({"name": name,
                        "content_path": f"{directory}/{name}" if directory else name,
                        "save_path": directory, "state": "complete"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read active and waiting aria2 downloads within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        req_timeout = _bounded_timeout(self._config.timeout, deadline)
        if req_timeout is None:
            return {}
        active = self._rpc("aria2.tellActive", [], _timeout=req_timeout) or []
        req_timeout2 = _bounded_timeout(self._config.timeout, deadline)
        waiting = (self._rpc("aria2.tellWaiting", [0, 200], _timeout=req_timeout2) or []) if req_timeout2 else []
        state_map = {"active": "downloading", "waiting": "queuedDL", "paused": "pausedDL",
                     "complete": "downloaded", "error": "error", "removed": "error"}
        out: dict[str, dict] = {}
        for row in (*active, *waiting):
            if not isinstance(row, dict) or row.get("followedBy"):
                continue
            gid = str(row.get("gid") or "").strip()
            info_hash = str(row.get("infoHash") or "").strip().lower()
            key = info_hash or gid
            if not key:
                continue
            name = (((row.get("bittorrent") or {}).get("info") or {}).get("name") or "")
            files = row.get("files") or []
            if not name and files:
                name = os.path.basename(str(files[0].get("path") or ""))
            total = max(0, int(row.get("totalLength") or 0))
            done = max(0, int(row.get("completedLength") or 0))
            speed = max(0, int(row.get("downloadSpeed") or 0))
            pct = round(max(0.0, min(100.0, (done / total) * 100.0)), 1) if total > 0 else 0.0
            eta = int((total - done) / speed) if (speed > 0 and total > done) else None
            out[key] = {
                "name": str(name or key)[:240],
                "hash": info_hash,
                "progress": pct,
                "eta": eta if eta and 0 < eta < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": state_map.get(str(row.get("status") or "").lower(), "unknown"),
                "dl_detail": _without_url_secrets(str(row.get("errorMessage") or ""))[:300],
            }
        return out


@dataclass(frozen=True)
class FloodConfig:
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"     # a Flood tag
    save_path: str = ""
    timeout: int = 30


class Flood:
    """Flood's REST API, which authenticates with a cookie and nothing else.

    `POST /api/auth/authenticate` sets a JWT cookie and every later call
    depends on it; there is no key or header to send instead. So the cookie is
    kept on the session and re-minted when a call is refused, rather than
    re-authenticating on every request -- which would double the traffic to a
    UI that is already proxying a real torrent client behind it.

    Flood has tags rather than categories. Same job, so the category field
    drives them, and `completed` reports only what carries ours.
    """

    protocol = "torrent"
    name = "Flood"

    def __init__(self, config: FloodConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._authed = False

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.username)

    def _url(self, path: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/api{path}"

    def _login(self, *, _deadline: float | None = None) -> bool:
        """Authenticate Flood session cookie within any active probe deadline."""
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return False
        try:
            response = self._session.post(
                self._url("/auth/authenticate"),
                json={"username": self._config.username,
                      "password": self._config.password},
                timeout=req_timeout)
            response.raise_for_status()
        except requests.RequestException as err:
            log.warning("flood rejected the credentials: %s",
                        err.__class__.__name__)
            self._authed = False
            return False
        self._authed = True
        return True

    def _call(self, method: str, path: str, payload: dict | None = None, *,
              _deadline: float | None = None):
        """Send a Flood REST call, re-authenticating once on expired cookies."""
        for attempt in range(2):
            if not self._authed and not self._login(_deadline=_deadline):
                return None
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return None
            try:
                caller = getattr(self._session, method)
                kwargs = {"timeout": req_timeout}
                if payload is not None:
                    kwargs["json"] = payload
                response = caller(self._url(path), **kwargs)
                status = getattr(response, "status_code", 200)
                if status in (401, 403) and attempt == 0:
                    # The token expired. One silent re-login, then believe it.
                    self._authed = False
                    continue
                response.raise_for_status()
                return response.json() if response.text else {}
            except (requests.RequestException, ValueError) as err:
                log.warning("flood %s failed: %s", path, err.__class__.__name__)
                return None
        return None

    def reachable(self) -> bool:
        if not self.configured:
            return False
        return self._call("get", "/auth/verify") is not None

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        body = {"urls": [magnet_or_url],
                "tags": [self._config.category] if self._config.category else [],
                "start": True}
        destination = save_path or self._config.save_path
        if destination:
            body["destination"] = destination
        if self._call("post", "/torrents/add-urls", body) is None:
            log.warning("flood refused the torrent")
            return False
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Flood torrents carrying our tag, bounded by `timeout`."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        body = self._call("get", "/torrents", _deadline=deadline) or {}
        out = []
        for torrent in (body.get("torrents") or {}).values():
            if not isinstance(torrent, dict):
                continue
            tags = torrent.get("tags") or []
            if self._config.category and self._config.category not in tags:
                continue
            # `status` is a list, not a word: a finished torrent that is still
            # seeding carries both "complete" and "seeding".
            if "complete" not in (torrent.get("status") or []):
                continue
            directory = torrent.get("directory") or ""
            name = torrent.get("name") or ""
            out.append({"name": name,
                        "content_path": f"{directory}/{name}" if directory else name,
                        "save_path": directory, "state": "complete"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read Flood torrent progress carrying our tag within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        body = self._call("get", "/torrents", _deadline=deadline) or {}
        out: dict[str, dict] = {}
        for raw_hash, torrent in list((body.get("torrents") or {}).items())[:10000]:
            if not isinstance(torrent, dict):
                continue
            tags = torrent.get("tags") or []
            if self._config.category and self._config.category not in tags:
                continue
            h = str(torrent.get("hash") or raw_hash or "").strip().lower()
            if not h:
                continue
            statuses = {str(s).lower() for s in (torrent.get("status") or [])}
            pct = _finite(torrent.get("percentComplete"))
            total = max(0, int(torrent.get("sizeBytes") or 0))
            done = max(0, int(torrent.get("bytesDone") or 0))
            speed = max(0, int(torrent.get("downRate") or 0))
            eta_raw = _finite(torrent.get("eta"))
            if pct is None:
                pct = round(max(0.0, min(100.0, (done / total) * 100.0)), 1) if total > 0 else 0.0
            if "error" in statuses:
                dl_state = "error"
            elif "checking" in statuses:
                dl_state = "checkingDL"
            elif "complete" in statuses:
                dl_state = "downloaded"
            elif "downloading" in statuses:
                dl_state = "downloading"
            elif "stopped" in statuses or "inactive" in statuses:
                dl_state = "pausedDL"
            else:
                dl_state = "queuedDL"
            out[h] = {
                "name": str(torrent.get("name") or "")[:240],
                "hash": h,
                "tags": [str(t) for t in tags if str(t).strip()],
                "progress": round(max(0.0, min(100.0, pct)), 1),
                "eta": int(eta_raw) if eta_raw is not None and 0 < eta_raw < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": dl_state,
                "dl_detail": _without_url_secrets(str(torrent.get("message") or ""))[:300]
                if dl_state == "error" else "",
            }
        return out


@dataclass(frozen=True)
class FreeboxConfig:
    base_url: str            # http(s)://mafreebox.freebox.fr/api/v1
    app_id: str = ""
    app_token: str = ""
    save_path: str = ""
    category: str = ""       # becomes a subfolder; the box has no labels
    timeout: int = 30


class FreeboxDownload:
    """The Freebox's download manager, challenge and base64 and all.

    **The app_token is never sent.** `GET /login` returns a challenge, the app
    answers with HMAC-SHA1(app_token, challenge), and what comes back is a
    session token for the `X-Fbx-App-Auth` header. That token expires quietly,
    so a 403 opens a new session instead of being reported as a bad token.

    **Paths are base64 in both directions.** A directory typed into the form
    has to be encoded before it is sent, and the one the box reports back has
    to be decoded before the importer can look in it. Getting either wrong
    puts the files somewhere nobody searches, with no error anywhere.

    Obtaining an app_token in the first place requires somebody to physically
    authorise the app on the front panel of the box. ROMarr cannot do that and
    does not pretend to: the token is a field, and the operator fills it in.
    """

    protocol = "torrent"
    name = "Freebox"

    def __init__(self, config: FreeboxConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._token = ""
        self.last_job_id = ""

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.app_id
                    and self._config.app_token)

    def _url(self, path: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/{path.lstrip('/')}"

    def _open_session(self, *, _deadline: float | None = None) -> bool:
        """Negotiate a Freebox challenge-response session within any probe deadline."""
        try:
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return False
            challenge = self._session.get(
                self._url("login"), timeout=req_timeout).json()
            phrase = ((challenge.get("result") or {}).get("challenge") or "")
            if not phrase:
                log.warning("freebox issued no challenge")
                return False
            password = hmac.new(self._config.app_token.encode("ascii"),
                                phrase.encode("ascii"), hashlib.sha1).hexdigest()  # NOSONAR - Freebox OS API mandates HMAC-SHA1
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return False
            body = self._session.post(
                self._url("login/session"),
                json={"app_id": self._config.app_id, "password": password},
                timeout=req_timeout).json()
        except (requests.RequestException, ValueError, AttributeError) as err:
            log.warning("freebox login failed: %s", err.__class__.__name__)
            return False
        self._token = str((body.get("result") or {}).get("session_token") or "")
        if not self._token:
            log.warning("freebox refused the app token (%s)",
                        body.get("error_code"))
        return bool(self._token)

    def _call(self, method: str, path: str, *, data=None, payload=None,
              _deadline: float | None = None) -> dict:
        """Issue one Freebox API call, refreshing expired session tokens once."""
        for attempt in range(2):
            if not self._token and not self._open_session(_deadline=_deadline):
                return {}
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return {}
            try:
                kwargs = {"timeout": req_timeout,
                          "headers": {"X-Fbx-App-Auth": self._token}}
                if data is not None:
                    kwargs["data"] = data
                if payload is not None:
                    kwargs["json"] = payload
                response = getattr(self._session, method)(self._url(path), **kwargs)
                if getattr(response, "status_code", 200) in (401, 403) \
                        and attempt == 0:
                    self._token = ""
                    continue
                return response.json() or {}
            except (requests.RequestException, ValueError) as err:
                log.warning("freebox %s failed: %s", path,
                            err.__class__.__name__)
                return {}
        return {}

    def reachable(self) -> bool:
        return bool(self.configured and (self._token or self._open_session()))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        self.last_job_id = ""
        if not self.configured:
            return False
        form = {"download_url": magnet_or_url}
        directory = save_path or self._config.save_path
        if directory and self._config.category:
            directory = f"{directory.rstrip('/')}/{self._config.category}"
        if directory:
            form["download_dir"] = base64.b64encode(
                directory.encode("utf-8")).decode("ascii")
        body = self._call("post", "downloads/add", data=form)
        if not body.get("success"):
            log.warning("freebox refused the download (%s)",
                        body.get("error_code"))
            return False
        res = body.get("result") if isinstance(body.get("result"), dict) else {}
        if res.get("id") is not None:
            self.last_job_id = str(res["id"]).strip()
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Freebox downloads, bounded by `timeout`."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        body = self._call("get", "downloads/", _deadline=deadline)
        out = []
        for task in body.get("result") or []:
            if not isinstance(task, dict) or task.get("status") != "done":
                continue
            directory = _from_base64(task.get("download_dir") or "")
            name = task.get("name") or ""
            out.append({"name": name,
                        "content_path": f"{directory}/{name}" if directory else name,
                        "save_path": directory, "state": "done"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read Freebox download progress within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        body = self._call("get", "downloads/", _deadline=deadline)
        state_map = {
            "stopped": "pausedDL", "queued": "queuedDL", "starting": "queuedDL",
            "downloading": "downloading", "stopping": "pausedDL", "error": "error",
            "done": "downloaded", "checking": "checkingDL", "repairing": "unpacking",
            "extracting": "unpacking", "seeding": "uploading", "retry": "queuedDL",
        }
        out: dict[str, dict] = {}
        for task in (body.get("result") or [])[:500]:
            if not isinstance(task, dict):
                continue
            ident = str(task.get("id") or task.get("name") or "").strip()
            if not ident:
                continue
            total = max(0, int(task.get("size") or 0))
            done = max(0, int(task.get("rx_bytes") or 0))
            speed = max(0, int(task.get("rx_rate") or 0))
            rx_pct = _finite(task.get("rx_pct"))
            pct = round(max(0.0, min(100.0, rx_pct / 100.0)), 1) if rx_pct is not None else (
                round(max(0.0, min(100.0, (done / total) * 100.0)), 1) if total > 0 else 0.0
            )
            eta_raw = _finite(task.get("eta"))
            out[ident] = {
                "name": str(task.get("name") or ident)[:240],
                "progress": pct,
                "eta": int(eta_raw) if eta_raw is not None and 0 < eta_raw < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": state_map.get(str(task.get("status") or "").lower(), "unknown"),
                "dl_detail": _without_url_secrets(str(task.get("error") or ""))[:300],
                "_romarr_exact_title": True,
            }
        return out


def _from_base64(value: str) -> str:
    """Decode a Freebox path, or hand back what we were given.

    A path that is not valid base64 is far more likely to be a box answering
    in plain text than a corrupt field, and turning that into an exception
    would lose every other download in the same sweep.
    """
    try:
        return base64.b64decode(value).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return value


#: The uTorrent WebUI's torrent list is positional: an array per torrent with
#: nothing naming the slots. Hadouken copied the format wholesale, so both
#: read it through these. Only the four that matter here are named.
UTORRENT_HASH = 0
UTORRENT_STATUS = 1
UTORRENT_NAME = 2
UTORRENT_SIZE = 3
UTORRENT_PROGRESS = 4        # tenths of a percent, so 1000 is finished
UTORRENT_DOWNLOADED = 5
UTORRENT_DL_SPEED = 9
UTORRENT_ETA = 10
UTORRENT_LABEL = 11
UTORRENT_SAVE_PATH = 26


def _utorrent_progress(rows, category: str) -> dict[str, dict]:
    """Per-infohash progress from a uTorrent/Hadouken torrent list."""
    out: dict[str, dict] = {}
    for row in (rows or [])[:10000]:
        if not isinstance(row, (list, tuple)) or len(row) <= UTORRENT_LABEL:
            continue
        if category and str(row[UTORRENT_LABEL] or "") != category:
            continue
        h = str(row[UTORRENT_HASH] or "").strip().lower()
        if not h:
            continue
        try:
            permille = int(row[UTORRENT_PROGRESS] or 0)
            status_bits = int(row[UTORRENT_STATUS] or 0)
            total = max(0, int(row[UTORRENT_SIZE] or 0))
            done = max(0, int(row[UTORRENT_DOWNLOADED] or 0))
            speed = max(0, int(row[UTORRENT_DL_SPEED] or 0))
            eta_raw = int(row[UTORRENT_ETA] or -1)
        except (TypeError, ValueError):
            continue
        if status_bits & 16:
            dl_state = "error"
        elif status_bits & 2:
            dl_state = "checkingDL"
        elif permille >= 1000:
            dl_state = "downloaded"
        elif status_bits & 32:
            dl_state = "pausedDL"
        elif status_bits & 1:
            dl_state = "downloading"
        else:
            dl_state = "queuedDL"
        out[h] = {
            "name": str(row[UTORRENT_NAME] or "")[:240],
            "hash": h,
            "progress": round(max(0.0, min(100.0, permille / 10.0)), 1),
            "eta": eta_raw if 0 < eta_raw < 8640000 else None,
            "speed": speed,
            "size": total if total > 0 else None,
            "downloaded": done if total > 0 else None,
            "dl_state": dl_state,
        }
    return out


def _utorrent_completed(rows, category: str) -> list[dict]:
    """Finished torrents from a uTorrent-shaped list, ours only."""
    out = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) <= UTORRENT_SAVE_PATH:
            continue
        try:
            progress = int(row[UTORRENT_PROGRESS])
        except (TypeError, ValueError):
            continue
        if progress < 1000:
            continue
        if category and str(row[UTORRENT_LABEL] or "") != category:
            continue
        name = str(row[UTORRENT_NAME] or "")
        directory = str(row[UTORRENT_SAVE_PATH] or "")
        out.append({"name": name,
                    "content_path": f"{directory}/{name}" if directory else name,
                    "save_path": directory, "state": "complete"})
    return out


@dataclass(frozen=True)
class HadoukenConfig:
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"
    timeout: int = 30


class Hadouken:
    """Hadouken's JSON-RPC, and the uTorrent-shaped arrays it answers with.

    `webui.list` does not return objects. It returns the uTorrent WebUI's
    positional arrays, which is why the index constants above this class
    exist: without them the completion check is `row[4] >= 1000` and nobody
    reading it a year later knows what row 4 was.

    Offered because installs of it exist and its API still answers, not
    because it is a good idea: Hadouken has been unmaintained since 2015. An
    operator with a free choice should make a different one, which is what the
    field help says.
    """

    protocol = "torrent"
    name = "Hadouken"
    RPC_PATH = "/api"

    def __init__(self, config: HadoukenConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _rpc(self, method: str, params: list | None = None, *,
             _timeout: float | None = None):
        """Send one Hadouken JSON-RPC request with optional timeout bound."""
        if _timeout is not None and float(_timeout) <= 0:
            return None
        req_timeout = (self._config.timeout if _timeout is None
                       else max(0.01, min(float(self._config.timeout), float(_timeout))))
        url = self._config.base_url.rstrip("/") + self.RPC_PATH
        auth = ((self._config.username, self._config.password)
                if self._config.username else None)
        try:
            response = self._session.post(
                url, json={"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params or []},
                auth=auth, timeout=req_timeout)
            response.raise_for_status()
            body = response.json() or {}
        except (requests.RequestException, ValueError) as err:
            log.warning("hadouken %s failed: %s", method,
                        err.__class__.__name__)
            return None
        if body.get("error"):
            log.warning("hadouken refused %s: %s", method, body.get("error"))
            return None
        return body.get("result")

    def reachable(self) -> bool:
        return bool(self.configured and self._rpc("core.getSystemInfo"))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        result = self._rpc("webui.addTorrent",
                           ["url", magnet_or_url,
                            {"label": self._config.category}])
        # It answers with an empty string on success, so anything that is not
        # None is an acceptance -- `if not result` would call every success a
        # refusal.
        if result is None:
            log.warning("hadouken rejected the torrent")
            return False
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished Hadouken downloads carrying our label, bounded by `timeout`."""
        if not self.configured:
            return []
        body = self._rpc("webui.list", _timeout=timeout) or {}
        return _utorrent_completed(body.get("torrents"), self._config.category)

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read Hadouken torrent progress within `deadline`."""
        if not self.configured:
            return {}
        req_timeout = _bounded_timeout(self._config.timeout, deadline)
        if req_timeout is None:
            return {}
        body = self._rpc("webui.list", _timeout=req_timeout) or {}
        return _utorrent_progress(body.get("torrents"), self._config.category)


@dataclass(frozen=True)
class UTorrentConfig:
    base_url: str
    username: str = ""
    password: str = ""
    category: str = "romarr"
    timeout: int = 30


class UTorrent:
    """uTorrent and BitTorrent's Web UI, with the token dance it requires.

    Every call needs `token=` from `/gui/token.html`, which is an HTML
    fragment holding the token in a div rather than anything resembling an
    API. The token is bound to the cookie that same response sets, so the two
    are taken together and re-taken together; keeping one and losing the other
    produces a refusal that looks like a wrong password.

    **A label cannot be set while adding a URL.** The WebUI's `add-url` takes
    no label, and `setprops` needs the infohash, which `add-url` does not
    return. A magnet carries its own hash, so that case is labelled straight
    after the add; a .torrent URL does not, and that release lands unlabelled.
    Said out loud in the field help, because a category that silently applies
    to half the grabs is worse than one that never does.
    """

    protocol = "torrent"
    name = "uTorrent"
    GUI_PATH = "/gui/"

    #: The token lives in `<div id='token' style='display:none;'>TOKEN</div>`.
    _TOKEN = re.compile(r"<div[^>]*id=['\"]token['\"][^>]*>([^<]+)</div>", re.I)

    #: A magnet's infohash: 40 hex characters. Base32 magnets exist and are
    #: not converted here -- an unlabelled torrent beats a wrong hash.
    _BTIH = re.compile(r"\bxt=urn:btih:([0-9a-fA-F]{40})\b")

    def __init__(self, config: UTorrentConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._token = ""

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _auth(self):
        return ((self._config.username, self._config.password)
                if self._config.username else None)

    def _fetch_token(self, *, _deadline: float | None = None) -> bool:
        """Fetch a uTorrent WebUI CSRF token and cookie pair."""
        req_timeout = _bounded_timeout(self._config.timeout, _deadline)
        if req_timeout is None:
            return False
        url = self._config.base_url.rstrip("/") + self.GUI_PATH + "token.html"
        try:
            response = self._session.get(url, auth=self._auth(),
                                         timeout=req_timeout)
            response.raise_for_status()
        except requests.RequestException as err:
            log.warning("utorrent would not issue a token: %s",
                        err.__class__.__name__)
            return False
        found = self._TOKEN.search(response.text or "")
        self._token = found.group(1).strip() if found else ""
        if not self._token:
            log.warning("utorrent's token page held no token")
        return bool(self._token)

    def _call(self, params: dict, *, _deadline: float | None = None) -> dict:
        """Invoke a uTorrent WebUI action, refreshing stale tokens once."""
        url = self._config.base_url.rstrip("/") + self.GUI_PATH
        for attempt in range(2):
            if not self._token and not self._fetch_token(_deadline=_deadline):
                return {}
            req_timeout = _bounded_timeout(self._config.timeout, _deadline)
            if req_timeout is None:
                return {}
            try:
                response = self._session.get(
                    url, params={"token": self._token, **params},
                    auth=self._auth(), timeout=req_timeout)
                if getattr(response, "status_code", 200) in (400, 401) \
                        and attempt == 0:
                    # The token went stale with the session. Take a new pair.
                    self._token = ""
                    continue
                response.raise_for_status()
                return response.json() or {}
            except (requests.RequestException, ValueError) as err:
                log.warning("utorrent call failed: %s", err.__class__.__name__)
                return {}
        return {}

    def reachable(self) -> bool:
        if not self.configured:
            return False
        return bool(self._call({"action": "getsettings"}))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        if not self._call({"action": "add-url", "s": magnet_or_url}):
            log.warning("utorrent rejected the torrent")
            return False
        found = self._BTIH.search(magnet_or_url or "")
        if found and self._config.category:
            # Best effort, like Deluge's label: the torrent is added either
            # way, and a missing label is not a reason to call the add a
            # failure.
            self._call({"action": "setprops", "hash": found.group(1).upper(),
                        "s": "label", "v": self._config.category})
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished uTorrent downloads carrying our label, bounded by `timeout`."""
        if not self.configured:
            return []
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        body = self._call({"list": 1}, _deadline=deadline)
        return _utorrent_completed(body.get("torrents"), self._config.category)

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read uTorrent download progress within `deadline`."""
        if not self.configured:
            return {}
        if deadline is None:
            deadline = time.monotonic() + 2
        body = self._call({"list": 1}, _deadline=deadline)
        return _utorrent_progress(body.get("torrents"), self._config.category)


@dataclass(frozen=True)
class PorlaConfig:
    base_url: str
    api_token: str = ""
    save_path: str = ""
    category: str = "romarr"
    timeout: int = 30


class Porla:
    """porla's JSON-RPC, whose params are an object and not an array.

    Every other JSON-RPC client in this module sends a positional list.
    porla takes a named object, and handing it a list is a parse error rather
    than a wrong answer -- so the two dialects are worth keeping apart in the
    reader's head.

    Completion is `progress`, a fraction, not a state word: a torrent that has
    all its bytes reads 1.0 whether it is seeding, paused or idle.
    """

    protocol = "torrent"
    name = "porla"
    RPC_PATH = "/api/v1/jsonrpc"

    def __init__(self, config: PorlaConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url and self._config.api_token)

    def _rpc(self, method: str, params: dict | None = None, *,
             _timeout: float | None = None):
        """Send one porla JSON-RPC request with optional timeout bound."""
        if _timeout is not None and float(_timeout) <= 0:
            return None
        req_timeout = (self._config.timeout if _timeout is None
                       else max(0.01, min(float(self._config.timeout), float(_timeout))))
        url = self._config.base_url.rstrip("/") + self.RPC_PATH
        try:
            response = self._session.post(
                url, json={"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params or {}},
                headers={"Authorization": f"Bearer {self._config.api_token}"},
                timeout=req_timeout)
            response.raise_for_status()
            body = response.json() or {}
        except (requests.RequestException, ValueError) as err:
            log.warning("porla %s failed: %s", method, err.__class__.__name__)
            return None
        if body.get("error"):
            log.warning("porla refused %s: %s", method,
                        (body.get("error") or {}).get("message"))
            return None
        return body.get("result")

    def reachable(self) -> bool:
        return bool(self.configured and self._rpc("sys.versions"))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        params = {"magnet_uri": magnet_or_url}
        target = save_path or self._config.save_path
        if target:
            params["save_path"] = target
        result = self._rpc("torrents.add", params)
        if not result or not result.get("info_hash"):
            log.warning("porla rejected the torrent")
            return False
        return True

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Finished porla downloads, bounded by `timeout`."""
        if not self.configured:
            return []
        params = {"page_size": 500}
        if self._config.category:
            params["filters"] = {"category": self._config.category}
        result = self._rpc("torrents.list", params, _timeout=timeout) or {}
        out = []
        for torrent in result.get("torrents") or []:
            if not isinstance(torrent, dict):
                continue
            try:
                if float(torrent.get("progress") or 0) < 1:
                    continue
            except (TypeError, ValueError):
                continue
            directory = torrent.get("save_path") or ""
            name = torrent.get("name") or ""
            out.append({"name": name,
                        "content_path": f"{directory}/{name}" if directory else name,
                        "save_path": directory, "state": "complete"})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read porla torrent progress within `deadline`."""
        if not self.configured:
            return {}
        req_timeout = _bounded_timeout(self._config.timeout, deadline)
        if req_timeout is None:
            return {}
        params: dict[str, object] = {"page_size": 500}
        if self._config.category:
            params["filters"] = {"category": self._config.category}
        result = self._rpc("torrents.list", params, _timeout=req_timeout) or {}
        out: dict[str, dict] = {}
        for torrent in (result.get("torrents") or [])[:10000]:
            if not isinstance(torrent, dict):
                continue
            ih = torrent.get("info_hash")
            if isinstance(ih, list):
                h = str(ih[0] or (ih[1] if len(ih) > 1 else "") or "").strip().lower()
            else:
                h = str(ih or "").strip().lower()
            if not h:
                continue
            pct_raw = _finite(torrent.get("progress") or 0)
            if pct_raw is None:
                continue
            pct = round(max(0.0, min(1.0, pct_raw)) * 100.0, 1)
            speed = max(0, int(torrent.get("download_rate") or 0))
            total = max(0, int(torrent.get("size") or 0))
            done = max(0, int(torrent.get("total_done") or 0))
            eta_raw = _finite(torrent.get("eta"))
            flags = torrent.get("flags") or []
            if torrent.get("error"):
                dl_state = "error"
            elif pct >= 100.0:
                dl_state = "downloaded"
            elif "paused" in flags:
                dl_state = "pausedDL"
            else:
                dl_state = "downloading" if speed > 0 else "queuedDL"
            out[h] = {
                "name": str(torrent.get("name") or "")[:240],
                "hash": h,
                "progress": pct,
                "eta": int(eta_raw) if eta_raw is not None and 0 < eta_raw < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": done if total > 0 else None,
                "dl_state": dl_state,
            }
        return out


@dataclass(frozen=True)
class DebridConfig:
    """What every debrid service needs, because they all need the same three.

    One dataclass rather than seven: the services differ in their API, not in
    what an operator has to type. A token, somewhere to put the bytes, and the
    endpoint. `username` is carried for the one of them that authenticates
    with an account rather than a key.
    """

    api_token: str
    save_path: str           # where fetched files land; the import reads here
    base_url: str = ""
    username: str = ""
    password: str = ""
    timeout: int = 30


@dataclass(frozen=True)
class _DebridJob:
    """One finished remote download, with optional stable local identity."""

    name: str
    links: list
    info_hash: str = ""
    job_id: str = ""
    folder: str = ""


class DebridClient:
    """The half of a debrid service that is the same for all of them.

    A debrid service is not a download client the way qBittorrent is. It takes
    the release, fetches it on its own hardware, and then offers HTTP links.
    ROMarr's job is the last leg: get the bytes onto a path the importer can
    read. So `add` hands the release to the cloud and `completed` walks what
    THIS ROMarr sent, resolves each finished item to direct links, and
    downloads them into `save_path` -- after which the normal import pipeline
    takes over as if a local client had produced the files.

    **Only what this ROMarr added is ever touched.** Not one of these services
    has a category or a label to filter on, so the ledger of our own ids --
    kept in a dotfile beside the downloads, so that moving the directory moves
    the queue with it -- is the only thing standing between "import my grabs"
    and "import whatever else this account happens to hold".

    A subclass supplies four things: how to check the account (`reachable`),
    how to hand over a release (`add`), which of our items are finished
    (`_finished`), and how to turn one item's link into a direct URL
    (`_resolve` -- and most do not need to, because most hand out a usable URL
    with the listing). Everything under that -- the ledger, the streaming
    download, the .partial rename, the skip-what-is-already-here rule -- is
    identical for all of them and lives here once.
    """

    protocol = "torrent"
    name = "Debrid"
    #: Whether this service unlocks file-host links (1fichier, gofile…) as
    #: well as magnets. The services that do override `_resolve` to unlock.
    takes_hoster_links = False
    #: Its own `/hosts` list, read once an hour: (monotonic time, domains).
    _hosts_cache: tuple[float, frozenset] | None = None

    #: Per service, so two rows pointed at the same save path do not read each
    #: other's ids and "import" the other's downloads.
    LEDGER = ".romarr-debrid.json"
    _ledger_lock = threading.Lock()

    #: What the status row calls a finished item. Cosmetic, but each service
    #: has its own word for it and echoing theirs makes a log readable.
    DONE_STATE = "downloaded"

    def __init__(self, config, session: requests.Session | None = None):
        """Initialize the debrid client with its configuration and HTTP session."""
        self._config = config
        self._session = session or requests.Session()
        self._probe_state = threading.local()
        self._fetched_lock = threading.RLock()
        self._fetched_local: dict[str, dict] = {}
        self._rate_limit_lock = threading.Lock()
        self._rate_limited_until: float = 0.0
        self._rate_limit_streak: int = 0

    @property
    def configured(self) -> bool:
        return bool(self._config.api_token and self._config.save_path)

    # -- talking to the service ---------------------------------------------

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._config.api_token}"}

    def _get_probe_deadline(self) -> float | None:
        """Return the current thread's active Queue probe deadline, or None."""
        state = getattr(self, "_probe_state", None)
        return getattr(state, "deadline", None) if state is not None else None

    def _set_probe_deadline(self, deadline: float | None) -> None:
        """Store the current thread's active Queue probe deadline."""
        state = getattr(self, "_probe_state", None)
        if state is None:
            state = threading.local()
            self._probe_state = state
        state.deadline = deadline

    def _probe_timed_out(self) -> bool:
        """True when an active Queue probe deadline has elapsed."""
        deadline = self._get_probe_deadline()
        return deadline is not None and time.monotonic() >= deadline

    def _request_timeout(self) -> float:
        """Bounded HTTP request timeout respecting any active probe deadline."""
        base = float(getattr(self._config, "timeout", 30) or 30)
        deadline = self._get_probe_deadline()
        if deadline is None:
            return base
        return min(base, max(0.01, deadline - time.monotonic()))

    def _invalidate_poll_cache(self) -> None:
        """Clear any short-lived listing cache after ledger changes."""

    def _is_rate_limited(self) -> bool:
        """True while backing off after HTTP 429 or an explicit rate-limit refusal."""
        lock = getattr(self, "_rate_limit_lock", None)
        if lock is None:
            return False
        with lock:
            return time.monotonic() < getattr(self, "_rate_limited_until", 0.0)

    def _note_rate_limit(self, response=None) -> float:
        """Record a rate-limit response and pause polling via Retry-After or backoff."""
        retry_after: float | None = retry_after_seconds(response) if response is not None else None
        self._last_api_error = True
        lock = getattr(self, "_rate_limit_lock", None)
        if lock is None:
            return max(5.0, min(600.0, retry_after or 30.0))
        with lock:
            streak = getattr(self, "_rate_limit_streak", 0)
            if retry_after is not None and retry_after > 0:
                delay = max(5.0, min(600.0, retry_after))
            else:
                delay = min(300.0, 30.0 * (2 ** min(streak, 4)))
            self._rate_limit_streak = streak + 1
            self._rate_limited_until = max(
                getattr(self, "_rate_limited_until", 0.0),
                time.monotonic() + delay,
            )
        log.warning("%s rate-limited (HTTP 429); pausing API polling for %ds",
                    self.name, int(round(delay)))
        return delay

    def _clear_rate_limit(self) -> None:
        lock = getattr(self, "_rate_limit_lock", None)
        if lock is None:
            return
        with lock:
            self._rate_limit_streak = 0

    def _get(self, path: str, params: dict | None = None):
        """Perform a bounded GET request against the debrid API."""
        if self._probe_timed_out():
            return None
        if self._is_rate_limited():
            self._last_api_error = True
            return None
        # params is only passed when there is one: a service whose GETs never
        # take a query string should not have every call carry an empty dict.
        kwargs = {"headers": self._headers(), "timeout": self._request_timeout()}
        if params:
            kwargs["params"] = params
        try:
            response = self._session.get(f"{self._config.base_url}{path}", **kwargs)
            if getattr(response, "status_code", 0) == 429:
                self._note_rate_limit(response)
                return None
            response.raise_for_status()
            self._clear_rate_limit()
            return response.json()
        except (requests.RequestException, ValueError) as err:
            self._last_api_error = True
            log.warning("%s GET %s failed: %s", self.name, path,
                        err.__class__.__name__)
            return None

    def _post(self, path: str, data: dict | None = None, files=None):
        """Perform a bounded POST request against the debrid API."""
        if self._probe_timed_out():
            return None
        if self._is_rate_limited():
            self._last_api_error = True
            return None
        kwargs = {"data": data, "headers": self._headers(),
                  "timeout": self._request_timeout()}
        if files is not None:
            kwargs["files"] = files
        try:
            response = self._session.post(f"{self._config.base_url}{path}", **kwargs)
            if getattr(response, "status_code", 0) == 429:
                self._note_rate_limit(response)
                return None
            response.raise_for_status()
            self._clear_rate_limit()
            if not response.text:
                return {}
            return response.json()
        except (requests.RequestException, ValueError) as err:
            self._last_api_error = True
            log.warning("%s POST %s failed: %s", self.name, path,
                        err.__class__.__name__)
            return None

    # -- the ledger of what is ours -----------------------------------------

    def _ledger_path(self) -> Path:
        return Path(self._config.save_path) / self.LEDGER

    def _all_ours(self) -> list:
        """Read every ledger entry, including retired `imported` records."""
        try:
            return list(json.loads(self._ledger_path().read_text()))
        except (OSError, ValueError):
            return []

    def _ours(self) -> list:
        return [
            entry for entry in self._all_ours()
            if not (isinstance(entry, dict) and entry.get("imported"))
        ]

    @staticmethod
    def _entry_id(entry) -> str:
        """An entry's id, whichever of the two shapes it is.

        A bare id is enough for the services whose listing endpoint returns
        everything else; the ones whose listing loses the name or the link
        record those alongside it. Both shapes live in the same file, and one
        reader for both keeps a ledger written by an older ROMarr working.
        """
        if isinstance(entry, dict):
            return str(entry.get("id", ""))
        return str(entry)

    def _job_id_for_entry(self, entry) -> str:
        """Canonical queue identity recorded for a ledger entry."""
        return self._entry_id(entry)

    def _remember(self, item_id, **extra) -> bool:
        """Atomically record a submitted job, including across concurrent grabs."""
        path = self._ledger_path()
        tmp = None
        with self._ledger_lock:
            try:
                try:
                    entries = json.loads(path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    entries = []
                if not isinstance(entries, list):
                    raise ValueError("expected a debrid ledger list")
                # A second game from the same collection torrent is a job of
                # its own: same service id, its own selection, so it stages
                # and completes under its own identity.
                existing_idx = next(
                    (i for i, entry in enumerate(entries)
                     if self._entry_matches(entry, item_id, extra.get("select"))),
                    None,
                )
                if existing_idx is not None:
                    existing = entries[existing_idx]
                    prev_gen = int(existing.get("generation") or 0) if isinstance(existing, dict) else 0
                    base = existing if isinstance(existing, dict) else {"id": str(existing)}
                    revived = {k: v for k, v in base.items()
                               if k not in ("imported", "failed")}
                    revived.update(extra)
                    revived["generation"] = prev_gen + 1
                    entries[existing_idx] = revived
                else:
                    entries.append({"id": str(item_id), **extra} if extra else str(item_id))
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                 prefix=".romarr-debrid-", delete=False) as handle:
                    tmp = Path(handle.name)
                    json.dump(entries, handle)
                tmp.replace(path)
                self._invalidate_poll_cache()
                return True
            except (OSError, ValueError) as err:
                log.warning("could not record the %s item id: %s", self.name, type(err).__name__)
                return False
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)

    def mark_imported(self, download_id: str, *, expected_generation: int | None = None) -> bool:
        """Mark an imported ledger job so ROMarr stops polling or re-fetching it.

        When `expected_generation` is given, only retire the matching submission
        generation so a concurrent re-grab of the same torrent is never retired
        by an older import completing.
        """
        raw_id = str(download_id or "").strip()
        if not raw_id:
            return False
        path = self._ledger_path()
        tmp = None
        changed = False
        with self._ledger_lock:
            try:
                entries = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    return False
                for i, entry in enumerate(entries):
                    if self._job_id_for_entry(entry) == raw_id:
                        base = entry if isinstance(entry, dict) else {"id": str(entry)}
                        if (expected_generation is not None
                                and int(base.get("generation") or 0) != int(expected_generation)):
                            continue
                        if not base.get("imported"):
                            entries[i] = {**base, "imported": True}
                            changed = True
                if not changed:
                    return False
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                 prefix=".romarr-debrid-", delete=False) as handle:
                    tmp = Path(handle.name)
                    json.dump(entries, handle)
                tmp.replace(path)
            except (OSError, ValueError) as err:
                log.warning("could not mark %s item imported: %s", self.name, type(err).__name__)
                return False
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)
        self._invalidate_poll_cache()
        return True

    def remove_download(self, download_id: str, *, delete_files: bool = False) -> bool:
        """Remove a dead or cancelled job from the local ledger so polling stops."""
        raw_id = str(download_id or "").strip()
        if not raw_id:
            return False
        path = self._ledger_path()
        tmp = None
        removed = False
        with self._ledger_lock:
            try:
                entries = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    return False
                kept = [e for e in entries if self._job_id_for_entry(e) != raw_id]
                if len(kept) == len(entries):
                    return False
                removed = True
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                 prefix=".romarr-debrid-", delete=False) as handle:
                    tmp = Path(handle.name)
                    json.dump(kept, handle)
                tmp.replace(path)
            except (OSError, ValueError) as err:
                log.warning("could not remove %s ledger entry: %s", self.name, type(err).__name__)
                return False
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)
        if removed:
            self._invalidate_poll_cache()
            cache = self._read_fetched_cache()
            base = Path(self._config.save_path).resolve() if self._config.save_path else None
            for target_key, meta in list(cache.items()):
                row = meta.get("row") if isinstance(meta, dict) else None
                if isinstance(row, dict) and str(row.get("id") or "") == raw_id:
                    self._update_fetched_cache(target_key, clear_completed=True, clear_links=True)
                    if delete_files and base is not None:
                        try:
                            target_path = Path(target_key).resolve()
                            if target_path.is_relative_to(base) and target_path != base:
                                shutil.rmtree(target_path, ignore_errors=True)
                        except OSError:
                            pass
        return removed

    @classmethod
    def _entry_matches(cls, entry, item_id, select=None) -> bool:
        """Whether ledger `entry` is the job for `item_id` and this selection."""
        if cls._entry_id(entry) != str(item_id):
            return False
        wanted = [p for p in select or () if p]
        held = list(entry.get("select") or ()) if isinstance(entry, dict) else []
        # A whole-torrent job and a one-file job on the same torrent are two
        # different jobs, so an empty selection matches only an empty one.
        return held == wanted

    def _update_entry(self, item_id, select, **fields) -> bool:
        """Add `fields` to the ledger entry for `item_id` and `select`."""
        path = self._ledger_path()
        tmp = None
        with self._ledger_lock:
            try:
                entries = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    raise ValueError("expected a debrid ledger list")
                found = False
                for i, entry in enumerate(entries):
                    if self._entry_matches(entry, item_id, select):
                        base = entry if isinstance(entry, dict) else {"id": str(entry)}
                        entries[i] = {**base, **fields}
                        found = True
                if not found:
                    return False
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                 prefix=".romarr-debrid-", delete=False) as handle:
                    tmp = Path(handle.name)
                    json.dump(entries, handle)
                tmp.replace(path)
                return True
            except (OSError, ValueError) as err:
                log.warning("could not update the %s ledger: %s", self.name, type(err).__name__)
                return False
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)

    # -- one file out of a collection torrent --------------------------------

    #: Whether this service can fetch one exact file out of a collection
    #: torrent (MiNERVA). Not `supports_selective`, which means a local
    #: client with its own per-file completion rows.
    selects_collection_files = False

    @staticmethod
    def _selection_path(file_path: str) -> str:
        """The comparable form of a collection row's file path, or ""."""
        from .clients import _normalise_torrent_path
        return _normalise_torrent_path(file_path)

    def _failed_job_id(self, entry) -> str:
        """The queue identity a failed ledger entry is reported under."""
        return self._entry_id(entry)

    def _fail_selection(self, item_id: str, entry) -> bool:
        """Mark a one-file job whose collection does not hold that file."""
        detail = f"the selected collection path did not match a {self.name} file"
        return self._update_entry(item_id, entry.get("select"), failed=detail)

    def failed_jobs(self) -> list[dict]:
        """One-file jobs whose collection turned out not to hold the file."""
        if not self.configured or not self.selects_collection_files:
            return []
        # `scope` keeps the blocklist to this one file: the rest of the
        # collection is still good for every other game it holds.
        return [{"id": self._failed_job_id(entry), "name": self._entry_id(entry),
                 "detail": str(entry["failed"]), "release_fault": True,
                 "scope": str((entry.get("select") or [""])[0])}
                for entry in self._ours() if isinstance(entry, dict) and entry.get("failed")]

    @staticmethod
    def _selection_key(entry) -> str:
        """A short stable key for a selective entry, or "" for a whole torrent."""
        wanted = entry.get("select") if isinstance(entry, dict) else None
        if not wanted:
            return ""
        return hashlib.sha1("\n".join(wanted).encode("utf-8")).hexdigest()[:12]

    @classmethod
    def _selected(cls, entry, path: str) -> bool:
        """Whether a file at `path` in the torrent is one this job asked for.

        An entry with no "select" takes every file. The torrent's own top
        folder may or may not lead the path, as with qBittorrent.
        """
        wanted = entry.get("select") if isinstance(entry, dict) else None
        if not wanted:
            return True
        norm = cls._selection_path(path)
        if not norm:
            return False
        tail = norm.split("/", 1)[1] if "/" in norm else ""
        return norm in wanted or (bool(tail) and tail in wanted)

    # -- file-host links ----------------------------------------------------

    def _host_domains(self) -> frozenset:
        """Domains this service says it can unlock; empty when it cannot say."""
        return frozenset()

    def supports_host(self, host: str) -> bool:
        """Whether this service unlocks links on `host`.

        True when its host list could not be read: refusing a link the
        service might well unlock would be the worse mistake, and a link it
        cannot unlock fails at resolve time with its own reason.
        """
        if not self.takes_hoster_links:
            return False
        cached = self._hosts_cache
        if cached is None or time.monotonic() - cached[0] > 3600:
            try:
                domains = frozenset(d.lower() for d in self._host_domains())
            except Exception as err:   # a listing failure is not a refusal
                log.warning("%s host list could not be read: %s", self.name,
                            type(err).__name__)
                domains = frozenset()
            self._hosts_cache = cached = (time.monotonic(), domains)
        domains = cached[1]
        if not domains:
            return True
        host = (host or "").lower()
        while host:
            if host in domains:
                return True
            if "." not in host:
                return False
            host = host.split(".", 1)[1]
        return False

    @staticmethod
    def _is_hoster_link(url: str) -> bool:
        """An http(s) link to a file host's page -- not a .torrent file URL,
        which these services take only as an upload and is refused."""
        text = str(url or "")
        if not text.lower().startswith(("http://", "https://")):
            return False
        try:
            return not urlsplit(text).path.lower().endswith(".torrent")
        except ValueError:
            return False

    @staticmethod
    def _job_folder_name(name: str, fallback: str) -> str:
        """One safe folder name for a job: `completed` writes to save_path/name,
        so a source title such as "../Game (USA)" must never leave save_path."""
        unsafe = set("\\/:*?\"<>|") | {chr(c) for c in range(32)}
        clean = "".join(" " if ch in unsafe else ch for ch in str(name or "")).strip(" .")
        clean = re.sub(r"\s+", " ", clean)[:180]
        return clean if clean and clean not in (".", "..") else fallback

    def link_available(self, url: str) -> bool:
        """Whether the service says this file-host link can be fetched now.

        True when it cannot say: refusing a link the service might unlock is
        the worse mistake. Services with a link-check call override it.
        """
        return True

    def _add_hoster_link(self, url: str, name: str = "") -> bool:
        """Record a file-host link as one of our jobs; `completed` unlocks it.

        False when the ledger could not be written: a job nothing recorded
        would be reported as grabbed and never fetched.
        """
        key = "link:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        folder = self._job_folder_name(name, _basename_of(url) or key[5:])
        self._remember(key, link=url, name=folder)
        return any(self._entry_id(e) == key for e in self._ours())

    def _hoster_jobs(self) -> list[tuple[str, list]]:
        """`(name, [link])` for every file-host link this ROMarr added."""
        return [(self._job_folder_name(str(e.get("name") or ""), str(e.get("id"))[5:] or "download"),
                 [str(e["link"])])
                for e in self._ours() if isinstance(e, dict) and e.get("link")]

    @staticmethod
    def _is_hoster_entry(entry) -> bool:
        return isinstance(entry, dict) and bool(entry.get("link"))

    # -- the client interface -----------------------------------------------

    def active_downloads(self) -> list[dict]:
        """Items the cloud has finished that are still being fetched here.

        `completed(fetch=False)` reports an item only once every file is on
        disk, so an item the service finished while its local download is
        still running was neither complete nor active to the stalled-download
        sweep -- and was blocklisted for being slow to copy. An item the
        cloud has not finished is not reported: that is the stall to catch.
        """
        if not self.configured:
            return []
        try:
            finished = self._finished()
        except Exception:
            return []
        return [{"name": str(item[0]), "worker_active": True, "progress": 1.0}
                for item in finished if item]

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read cloud/fetch progress for debrid transfers within `deadline`."""
        if not self.configured:
            return {}
        out: dict[str, dict] = {}
        prev = self._get_probe_deadline()
        if deadline is not None:
            self._set_probe_deadline(deadline)
        try:
            rows = self.active_downloads()
        finally:
            self._set_probe_deadline(prev)
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id") or row.get("hash") or row.get("name") or "").strip()
            if not key:
                continue
            pct = _finite(row.get("progress"))
            pct_val = round(max(0.0, min(1.0, pct)) * 100.0, 1) if pct is not None else None
            speed = max(0, int(row.get("dlspeed") or row.get("speed") or 0))
            state = str(row.get("state") or ("downloading" if row.get("worker_active") else "queuedDL"))
            out[key] = {
                "name": str(row.get("name") or key)[:240],
                "hash": str(row.get("hash") or "").strip().lower(),
                "progress": pct_val,
                "eta": None,
                "speed": speed,
                "dl_state": state,
                "_romarr_exact_title": bool(not row.get("id") and not row.get("hash") and row.get("name")),
            }
        return out

    def _finished(self) -> list[tuple[str, list]]:
        """`(name, links)` for every one of our items the cloud has finished.

        A "link" is whatever this service needs to produce a URL later -- a
        string, or a tuple its own `_resolve` understands.
        """
        raise NotImplementedError

    def _resolve(self, link) -> tuple[str, str]:
        """`(filename, direct URL)` for one link.

        The default is for the services that hand out a usable URL with the
        listing, which is most of them. The ones that mint a URL per file, or
        that have to unrestrict first, override it.
        """
        if isinstance(link, tuple):
            return link
        return _basename_of(str(link)), str(link)

    def _fetched_cache_path(self) -> Path:
        """Path to the local cache of resolved link filenames and completed rows."""
        stem = self.LEDGER[:-5] if self.LEDGER.endswith(".json") else self.LEDGER
        return Path(self._config.save_path) / f"{stem}-fetched.json"

    @staticmethod
    def _link_key(link) -> str:
        """Stable key identifying one resolved debrid link entry."""
        if isinstance(link, tuple):
            return "tuple:" + json.dumps(list(link))
        return f"str:{link}"

    def _read_fetched_cache(self) -> dict[str, dict]:
        """Load per-target fetched filename and completion metadata."""
        lock = getattr(self, "_fetched_lock", None)
        if lock is None:
            return {}
        with lock:
            data: dict[str, dict] = {}
            if self._config.save_path:
                try:
                    raw = json.loads(self._fetched_cache_path().read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = {
                            str(k): dict(v)
                            for k, v in raw.items()
                            if isinstance(v, dict)
                        }
                except (OSError, ValueError):
                    pass
            for k, v in getattr(self, "_fetched_local", {}).items():
                if k not in data and isinstance(v, dict):
                    data[k] = dict(v)
            return data

    def _update_fetched_cache(self, target, *, resolved: dict[str, str] | None = None,
                              completed_row: dict | None = None,
                              files: list[str] | None = None,
                              clear_completed: bool = False,
                              clear_links: bool = False) -> None:
        """Persist or invalidate resolved filenames and completed row state for `target`."""
        lock = getattr(self, "_fetched_lock", None)
        if lock is None:
            return
        key = str(target)
        with lock:
            cache = self._read_fetched_cache()
            entry = dict(cache.get(key) or {})
            if clear_links:
                entry.pop("links", None)
            elif resolved:
                merged = dict(entry.get("links") or {})
                merged.update(resolved)
                entry["links"] = merged
            if clear_completed:
                entry.pop("row", None)
                entry.pop("files", None)
            elif completed_row is not None and files:
                entry["row"] = dict(completed_row)
                entry["files"] = list(files)
            if entry:
                cache[key] = entry
                self._fetched_local[key] = entry
            else:
                cache.pop(key, None)
                self._fetched_local.pop(key, None)
            if self._config.save_path:
                try:
                    path = self._fetched_cache_path()
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(path.suffix + ".tmp")
                    tmp.write_text(json.dumps(cache), encoding="utf-8")
                    tmp.replace(path)
                except OSError as err:
                    log.warning("could not record %s fetched cache: %s", self.name, err)

    def _recorded_links_for(self, target) -> dict[str, str]:
        """Return `{link_key: filename}` previously fetched into `target`."""
        entry = self._read_fetched_cache().get(str(target)) or {}
        links = entry.get("links")
        return {str(k): str(v) for k, v in links.items()} if isinstance(links, dict) else {}

    def _imported_job_ids(self) -> set[str]:
        """Job IDs already imported into the library that must not be polled again."""
        reader = getattr(self, "_all_ours", None)
        entries = reader() if callable(reader) else self._ours()
        return {
            self._job_id_for_entry(entry)
            for entry in entries
            if isinstance(entry, dict) and entry.get("imported")
        }

    def _entry_generations(self) -> dict[str, int]:
        """Return `{job_id: generation}` for active ledger entries."""
        out: dict[str, int] = {}
        for entry in self._ours():
            job_id = self._job_id_for_entry(entry)
            if job_id:
                out[job_id] = int(entry.get("generation") or 0) if isinstance(entry, dict) else 0
        return out

    def _cached_completed_rows(self) -> dict[str, dict]:
        """Return locally cached completed rows whose fetched files still exist without collisions."""
        imported_ids = self._imported_job_ids()
        gen_fn = getattr(self, "_entry_generations", None)
        generations = gen_fn() if callable(gen_fn) else {}
        verified: dict[str, dict] = {}
        for entry in self._read_fetched_cache().values():
            row = entry.get("row")
            files = entry.get("files")
            if not isinstance(row, dict) or not isinstance(files, list) or not files:
                continue
            row_id = str(row.get("id") or "")
            if row_id and row_id in imported_ids:
                continue
            names = [str(fname) for fname in files if fname]
            if len(names) != len(files):
                continue
            if len({os.path.normcase(name) for name in names}) != len(names):
                continue
            raw_path = str(row.get("content_path") or "")
            if not raw_path:
                continue
            target = Path(raw_path)
            if not target.is_dir():
                continue
            if all((target / name).is_file() for name in names):
                enriched = dict(row)
                if row_id and row_id in generations:
                    enriched["_debrid_generation"] = generations[row_id]
                verified[str(target)] = enriched
        return verified

    def _expected_filenames(self, links: list, target, *, fetch: bool = True) -> list[str] | None:
        """Return resolved filenames for `links` in `target`, or None if incomplete."""
        if not links:
            return []
        if not fetch:
            try:
                if not target.is_dir():
                    return None
                present = {
                    p.name
                    for p in target.iterdir()
                    if p.is_file() and not p.name.endswith(".partial")
                }
            except OSError:
                return None
            recorded = self._recorded_links_for(target)
            expected: list[str] = []
            seen_names: set[str] = set()
            default_resolve = type(self)._resolve is DebridClient._resolve
            for link in links:
                known = recorded.get(self._link_key(link), "")
                if not known:
                    if isinstance(link, tuple):
                        if len(link) == 2:
                            known = os.path.basename(str(link[0] or "").replace("\\", "/"))
                        elif len(link) == 3:
                            known = os.path.basename(str(link[2] or "").replace("\\", "/"))
                    elif default_resolve and isinstance(link, str):
                        known = _basename_of(link)
                if not known or known not in present:
                    return None
                norm_known = os.path.normcase(known)
                if norm_known in seen_names:
                    return None
                seen_names.add(norm_known)
                expected.append(known)
            return expected
        return None

    def completed(self, *, fetch=True, timeout: float | None = None) -> list[dict]:
        """Fetch what the cloud has finished, then report it like a local client."""
        if not self.configured:
            return []
        if not fetch and timeout is not None and float(timeout) <= 0:
            return list(self._cached_completed_rows().values()) if self._config.save_path else []
        if not fetch and self._config.save_path:
            cached = self._cached_completed_rows()
            save_root = Path(self._config.save_path)
            try:
                disk_dirs = {
                    p.name
                    for p in save_root.iterdir()
                    if p.is_dir() and any(
                        child.is_file() and not child.name.endswith(".partial")
                        for child in p.iterdir()
                    )
                } if save_root.is_dir() else set()
            except OSError:
                disk_dirs = set()
            cached_dirs = {Path(path).name for path in cached}
            if not (disk_dirs - cached_dirs):
                return list(cached.values())
        out = []
        seen_paths = set()
        self._last_api_error = False
        prev_deadline = self._get_probe_deadline()
        if timeout is not None:
            self._set_probe_deadline(time.monotonic() + max(0.0, float(timeout)))
        try:
            gen_fn = getattr(self, "_entry_generations", None)
            generations = gen_fn() if callable(gen_fn) else {}
            for entry in self._finished():
                job = entry if isinstance(entry, _DebridJob) else _DebridJob(*entry)
                links = job.links
                target = Path(self._config.save_path) / (job.folder or job.name)
                if self._fetch_links(links, target, fetch=fetch):
                    row = {"name": job.name, "content_path": str(target),
                           "save_path": self._config.save_path,
                           "state": self.DONE_STATE}
                    if job.info_hash:
                        row["hash"] = str(job.info_hash)
                    if job.job_id:
                        row["id"] = job.job_id
                        if job.job_id in generations:
                            row["_debrid_generation"] = generations[job.job_id]
                    if fetch and links:
                        recorded = self._recorded_links_for(target)
                        files = [recorded.get(self._link_key(link), "") for link in links]
                        if (len(files) == len(links) and all(files)
                                and len({os.path.normcase(f) for f in files}) == len(files)):
                            cache_row = {k: v for k, v in row.items() if k != "_debrid_generation"}
                            self._update_fetched_cache(
                                target, completed_row=cache_row, files=files,
                            )
                    out.append(row)
                    seen_paths.add(str(target))
                if self._probe_timed_out():
                    break
            # Always reconcile valid locally cached completions even when
            # fetch=True and cloud discovery returned no jobs or failed (#380).
            for content_path, row in self._cached_completed_rows().items():
                if content_path not in seen_paths:
                    out.append(row)
                    seen_paths.add(content_path)
        finally:
            self._set_probe_deadline(prev_deadline)
        return out

    def _hint_filename_for_link(self, link) -> str:
        """Best-effort local filename for a link without minting a new remote URL."""
        default_resolve = type(self)._resolve is DebridClient._resolve
        if isinstance(link, tuple):
            if len(link) == 2:
                return os.path.basename(str(link[0] or "").replace("\\", "/")).strip()
            if len(link) == 3:
                return os.path.basename(str(link[2] or "").replace("\\", "/")).strip()
        elif default_resolve and isinstance(link, str):
            return _basename_of(link)
        return ""

    def _fetch_links(self, links: list, target, *, fetch=True) -> bool:
        """Download every link into `target/`. True if all the files are
        present afterwards, counting ones a previous sweep already fetched."""
        if not fetch:
            if not links:
                return False
            return self._expected_filenames(links, target, fetch=False) is not None
        ok = True
        collided = False
        seen_names: set[str] = set()
        resolved_names: dict[str, str] = {}
        recorded = self._recorded_links_for(target)
        for link in links:
            link_key = self._link_key(link)
            known_name = recorded.get(link_key, "") or self._hint_filename_for_link(link)
            if known_name:
                known_dest = Path(target) / known_name
                norm_known = os.path.normcase(known_name)
                if known_dest.is_file() and norm_known not in seen_names:
                    seen_names.add(norm_known)
                    resolved_names[link_key] = known_dest.name
                    continue
            if self._is_rate_limited() or self._probe_timed_out():
                ok = False
                break
            filename, url = self._resolve(link)
            if not url:
                known_name = recorded.get(link_key, "")
                if known_name:
                    known_dest = target / known_name
                    norm_known = os.path.normcase(known_name)
                    if known_dest.is_file() and norm_known not in seen_names:
                        seen_names.add(norm_known)
                        resolved_names[link_key] = known_dest.name
                        continue
                ok = False
                continue
            safe_name = os.path.basename(str(filename or "").replace("\\", "/")).strip() or "download.bin"
            norm_name = os.path.normcase(safe_name)
            if norm_name in seen_names:
                log.warning("%s filename collision in %s: %s", self.name, target, safe_name)
                ok = False
                collided = True
                continue
            seen_names.add(norm_name)
            destination = target / safe_name
            if not destination.exists():
                if not self._download(url, destination):
                    ok = False
                    continue
            resolved_names[self._link_key(link)] = destination.name
        if collided:
            self._update_fetched_cache(target, clear_completed=True, clear_links=True)
            return False
        if resolved_names or not ok:
            self._update_fetched_cache(
                target,
                resolved=resolved_names or None,
                clear_completed=not ok,
            )
        return ok

    def _download(self, url: str, destination) -> bool:
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_suffix(destination.suffix + ".partial")
            with self._session.get(url, stream=True, timeout=self._config.timeout) as response:
                response.raise_for_status()
                with open(partial, "wb") as fh:
                    for chunk in response.iter_content(chunk_size=1 << 20):
                        fh.write(chunk)
            partial.replace(destination)
            return True
        except (requests.RequestException, OSError) as err:
            log.warning("%s download failed: %s", self.name,
                        err.__class__.__name__)
            return False


def _basename_of(url: str) -> str:
    """The filename a direct link implies.

    Any directory component is dropped for the same reason `_filename_for`
    drops one: a name arriving from somebody else's server does not get to
    choose a path on ours.
    """
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return os.path.basename(name.replace("\\", "/")).strip() or "download.bin"


@dataclass(frozen=True)
class RealDebridConfig:
    api_token: str
    save_path: str           # where fetched files land; the import reads here
    base_url: str = "https://api.real-debrid.com/rest/1.0"
    username: str = ""       # unused; kept so every debrid config is one shape
    timeout: int = 30


class RealDebrid(DebridClient):
    """Real-Debrid as a download client, not a browser plugin.

    The two things it needs that the shared base cannot know: a magnet has to
    have its files SELECTED after it is added or it sits in "waiting_files"
    for ever, and a link has to be unrestricted before it can be fetched.
    """

    name = "Real-Debrid"
    magnet_only = True
    takes_hoster_links = True
    TAKES_NAME = True

    LEDGER = ".romarr-realdebrid.json"
    DEFAULT_URL = "https://api.real-debrid.com/rest/1.0"

    def reachable(self) -> bool:
        if not self.configured:
            return False
        user = self._get("/user")
        return bool(user and user.get("id"))

    def _host_domains(self) -> frozenset:
        listed = self._get("/hosts/domains")
        return frozenset(str(d) for d in listed) if isinstance(listed, list) else frozenset()

    def link_available(self, url: str) -> bool:
        """/unrestrict/check: a deleted or offline file answers an error."""
        try:
            checked = self._post("/unrestrict/check", {"link": url})
        except Exception:
            return True
        if not isinstance(checked, dict):
            return True
        return not checked.get("error") and checked.get("supported", 1) != 0

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        self.last_job_id = ""
        if not self.configured:
            return False
        if self._is_hoster_link(magnet_or_url):
            # A file-host link: unlocked with /unrestrict/link when fetched.
            return self._add_hoster_link(magnet_or_url, name)
        if not magnet_or_url.startswith("magnet:"):
            # RD can ingest .torrent files too, but that is an upload flow;
            # magnets cover what indexers hand out. Saying so beats a 400.
            log.warning("real-debrid only accepts magnets; got a %s link",
                        magnet_or_url.split(":", 1)[0])
            return False
        body = self._post("/torrents/addMagnet", {"magnet": magnet_or_url})
        torrent_id = (body or {}).get("id")
        if not torrent_id:
            return False
        # Without file selection the torrent sits in "waiting_files" forever.
        # If a transient error or rate-limit cooldown prevents selectFiles right
        # after addMagnet, record `select_all_pending` so `_finished()` retries it.
        picked = self._post(f"/torrents/selectFiles/{torrent_id}", {"files": "all"})
        if picked is None:
            self._remember(str(torrent_id), select_all_pending=True)
        else:
            self._remember(str(torrent_id))
        self.last_job_id = str(torrent_id)
        return True

    selects_collection_files = True
    last_error = ""

    def add_magnet_selective(self, magnet: str, selected_file: str, *,
                             owned_selections=()) -> bool:
        """Add a collection magnet and select only `selected_file` on Real-Debrid.

        Real-Debrid downloads just the selected file, so nothing else in the
        collection is fetched by the service or by ROMarr. When the file list
        is not ready yet the job is recorded with its selection and the
        completion sweep selects it once Real-Debrid lists the files.
        """
        del owned_selections
        self.last_job_id = ""
        self.last_error = ""
        if not self.configured:
            self.last_error = "Real-Debrid needs an API token and save path"
            return False
        wanted = self._selection_path(selected_file)
        if not wanted:
            self.last_error = "the source did not provide a safe relative file path"
            return False
        if not str(magnet or "").startswith("magnet:"):
            self.last_error = "file selection requires a magnet link"
            return False
        body = self._post("/torrents/addMagnet", {"magnet": magnet})
        torrent_id = str((body or {}).get("id") or "")
        if not torrent_id:
            self.last_error = "Real-Debrid did not accept the magnet"
            return False
        entry = {"id": torrent_id, "select": [wanted]}
        for _ in range(5):
            outcome = self._select_collection_file(torrent_id, entry)
            if outcome is not None:
                break
            time.sleep(1)
        else:
            outcome = None
        if outcome is False:
            self.last_error = "the selected collection path did not match a Real-Debrid file"
            if not any(self._entry_id(e) == torrent_id for e in self._all_ours()) \
                    and not self._delete_torrent(torrent_id):
                self.last_error += ", and ROMarr could not remove the torrent from Real-Debrid"
            return False
        if not self._remember(torrent_id, select=[wanted]):
            self.last_error = "Real-Debrid accepted the magnet, but ROMarr could not save its ID"
            return False
        self.last_job_id = torrent_id
        return True

    def _select_collection_file(self, torrent_id: str, entry) -> bool | None:
        """Select the entry's files on a torrent waiting for a selection.

        True once selected, False when no file matches, None when Real-Debrid
        has not listed the files yet.
        """
        info = self._get(f"/torrents/info/{torrent_id}")
        if not isinstance(info, dict):
            return None
        files = info.get("files") if isinstance(info.get("files"), list) else []
        ours = [f for f in files if isinstance(f, dict) and f.get("id") is not None
                and self._selected(entry, str(f.get("path") or "").lstrip("/"))]
        if info.get("status") != "waiting_files_selection":
            if info.get("status") in ("magnet_conversion", "queued"):
                return None
            # Already selected, as when Real-Debrid hands back a torrent it
            # already holds: only good if our file is among the chosen ones.
            if files and all("selected" in f for f in files if isinstance(f, dict)):
                return any(f.get("selected") for f in ours)
            return True
        if not ours:
            return False
        picked = self._post(f"/torrents/selectFiles/{torrent_id}",
                            {"files": ",".join(str(f.get("id")) for f in ours)})
        return None if picked is None else True

    def _delete_torrent(self, torrent_id: str) -> bool:
        """DELETE /torrents/delete/{id}; True once the torrent is gone.

        A 404 means Real-Debrid no longer has it, which is what removal was
        for, so it counts as done rather than being retried every sweep.
        """
        try:
            response = self._session.delete(
                f"{self._config.base_url}/torrents/delete/{torrent_id}",
                headers=self._headers(), timeout=self._request_timeout())
            if response.status_code == 404:
                return True
            response.raise_for_status()
            return True
        except requests.RequestException as err:
            log.warning("%s could not remove torrent %s: %s", self.name, torrent_id,
                        err.__class__.__name__)
            return False

    def _fail_selection(self, torrent_id: str, entry) -> bool:
        """Retire a job whose collection turned out not to hold its file.

        The failure is recorded first: a torrent removed before the ledger
        said why would leave nothing to report. If recording fails the entry
        stays waiting; if removal fails `_finished` tries it again.
        """
        if not super()._fail_selection(torrent_id, entry):
            return False
        if self._delete_torrent(torrent_id):
            self._update_entry(torrent_id, entry.get("select"), removed=True)
        return True

    def _finished(self) -> list[_DebridJob | tuple[str, list, str]]:
        """List completed Real-Debrid torrents from our ledger."""
        out: list[_DebridJob | tuple[str, list, str]] = [
            (name, links, "") for name, links in self._hoster_jobs()
        ]
        for entry in self._ours():
            if self._probe_timed_out():
                break
            if self._is_hoster_entry(entry):
                continue
            if isinstance(entry, dict) and entry.get("failed"):
                if not entry.get("removed") and self._delete_torrent(self._entry_id(entry)):
                    self._update_entry(self._entry_id(entry), entry.get("select"), removed=True)
                continue
            torrent_id = self._entry_id(entry)
            info = self._get(f"/torrents/info/{torrent_id}")
            if info and info.get("status") == "waiting_files_selection":
                if isinstance(entry, dict) and entry.get("select"):
                    # Recorded before Real-Debrid had listed the collection's files.
                    if self._select_collection_file(torrent_id, entry) is False:
                        self._fail_selection(torrent_id, entry)
                    continue
                if isinstance(entry, dict) and entry.get("select_all_pending"):
                    picked = self._post(f"/torrents/selectFiles/{torrent_id}", {"files": "all"})
                    if picked is not None:
                        self._update_entry(torrent_id, None, select_all_pending=False)
                    continue
            if not info or info.get("status") != "downloaded":
                continue
            out.append(_DebridJob(
                name=info.get("filename") or torrent_id,
                links=info.get("links") or [],
                info_hash=info.get("hash") or "",
                job_id=str(torrent_id),
            ))
        return out

    def _resolve(self, link) -> tuple[str, str]:
        unrestricted = self._post("/unrestrict/link", {"link": link})
        if not unrestricted or not unrestricted.get("download"):
            return "", ""
        return (unrestricted.get("filename") or "download.bin",
                unrestricted["download"])


class AllDebrid(DebridClient):
    """AllDebrid, whose magnets and whose links are two different calls.

    v4.1 took the finished links out of `magnet/status` and put them behind
    `magnet/files`, which answers with a folder TREE rather than a list: `n`
    is a name, `l` a link, `e` the entries of a directory. Reading only the
    top level of that finds every file of a single-file torrent and none at
    all of a multi-file one -- so the tree is walked. Older installs still
    return `links` inline, which is why both are read.

    Everything is wrapped in `{"status": ..., "data": ...}`, and an HTTP 200
    with `"status": "error"` is a refusal, so the envelope is checked rather
    than the status code.
    """

    name = "AllDebrid"
    LEDGER = ".romarr-alldebrid.json"
    DEFAULT_URL = "https://api.alldebrid.com/v4"
    DONE_STATE = "ready"

    @staticmethod
    def _data(body) -> dict:
        if not body or body.get("status") != "success":
            return {}
        return body.get("data") or {}

    def reachable(self) -> bool:
        if not self.configured:
            return False
        return bool(self._data(self._get("/user")).get("user"))

    takes_hoster_links = True
    TAKES_NAME = True

    def link_available(self, url: str) -> bool:
        """/link/infos: a dead link comes back with an error of its own."""
        try:
            infos = self._data(self._post("/link/infos", {"link[]": url})).get("infos") or []
        except Exception:
            return True
        first = infos[0] if isinstance(infos, list) and infos else {}
        return not (isinstance(first, dict) and first.get("error"))

    def _host_domains(self) -> frozenset:
        hosts = self._data(self._get("/hosts")).get("hosts") or {}
        out = set()
        for spec in (hosts.values() if isinstance(hosts, dict) else []):
            for domain in (spec or {}).get("domains") or []:
                out.add(str(domain))
        return frozenset(out)

    def add(self, magnet_or_url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        if not self.configured:
            return False
        if self._is_hoster_link(magnet_or_url):
            # A file-host link: unlocked with /link/unlock when fetched.
            return self._add_hoster_link(magnet_or_url, name)
        if not magnet_or_url.startswith("magnet:"):
            # `magnets[]` takes a magnet or a bare infohash. A .torrent URL is
            # a different endpoint and a file upload; saying so beats a 400.
            log.warning("alldebrid only accepts magnets; got a %s link",
                        magnet_or_url.split(":", 1)[0])
            return False
        body = self._post("/magnet/upload", {"magnets[]": magnet_or_url})
        magnets = self._data(body).get("magnets") or []
        first = magnets[0] if magnets else {}
        if not isinstance(first, dict) or first.get("error") or not first.get("id"):
            log.warning("alldebrid rejected the magnet")
            return False
        self._remember(first["id"])
        return True

    def _finished(self) -> list[tuple[str, list]]:
        """List completed AllDebrid magnets from our ledger."""
        out = self._hoster_jobs()
        for entry in self._ours():
            if self._probe_timed_out():
                break
            if self._is_hoster_entry(entry):
                continue
            ident = self._entry_id(entry)
            magnet = self._data(self._post("/magnet/status", {"id": ident})) \
                .get("magnets") or {}
            if isinstance(magnet, list):
                magnet = magnet[0] if magnet else {}
            if str(magnet.get("status", "")).lower() != "ready":
                continue
            links = magnet.get("links")
            if links is None:
                raw_files = self._post("/magnet/files", {"id[]": ident})
                if not isinstance(raw_files, dict) or raw_files.get("status") != "success":
                    continue
                files = self._data(raw_files)
                rows = files.get("magnets") or []
                first = rows[0] if rows and isinstance(rows[0], dict) else {}
                links = _alldebrid_links(first.get("files"))
            else:
                links = [row.get("link") if isinstance(row, dict) else row
                         for row in links]
            out.append((magnet.get("filename") or ident,
                        [link for link in links if link]))
        return out

    def _resolve(self, link) -> tuple[str, str]:
        unlocked = self._data(self._post("/link/unlock", {"link": link}))
        if not unlocked.get("link"):
            return "", ""
        return (unlocked.get("filename") or _basename_of(unlocked["link"]),
                unlocked["link"])


def _alldebrid_links(tree) -> list[str]:
    """Every download link in an AllDebrid file tree, at any depth."""
    out = []
    for node in tree or []:
        if not isinstance(node, dict):
            continue
        if node.get("l"):
            out.append(node["l"])
        out.extend(_alldebrid_links(node.get("e")))
    return out


class Premiumize(DebridClient):
    """Premiumize.me, which finishes a transfer into a FOLDER, not a file.

    `transfer/list` gives a finished transfer a `folder_id`, and the files
    are one `folder/list` away -- each already carrying a direct `link`, so
    nothing has to be unrestricted. A single-file transfer sets `file_id`
    instead and has no folder at all, which is the case that quietly imports
    nothing if only `folder_id` is read.

    "finished" is not the only done state: a transfer that is being seeded
    back has every byte and reads `seeding`.
    """

    name = "Premiumize"
    LEDGER = ".romarr-premiumize.json"
    DEFAULT_URL = "https://www.premiumize.me/api"
    DONE_STATE = "finished"

    DONE = {"finished", "seeding"}

    def reachable(self) -> bool:
        if not self.configured:
            return False
        body = self._get("/account/info")
        return bool(body and body.get("status") == "success")

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        body = self._post("/transfer/create", {"src": magnet_or_url})
        if not body or body.get("status") != "success" or not body.get("id"):
            log.warning("premiumize rejected the transfer: %s",
                        (body or {}).get("message"))
            return False
        self._remember(body["id"])
        return True

    def _finished(self) -> list[tuple[str, list]]:
        """List completed Premiumize transfers from our ledger."""
        body = self._get("/transfer/list") or {}
        mine = {self._entry_id(e) for e in self._ours()}
        out = []
        for transfer in body.get("transfers") or []:
            if self._probe_timed_out():
                break
            if not isinstance(transfer, dict):
                continue
            if str(transfer.get("id")) not in mine:
                continue
            if str(transfer.get("status", "")).lower() not in self.DONE:
                continue
            name = transfer.get("name") or str(transfer.get("id"))
            links = self._links_for(transfer)
            if links is None:
                continue
            out.append((name, links))
        return out

    def _links_for(self, transfer: dict) -> list | None:
        """Resolve folder or single-file links for a Premiumize transfer, or None if unavailable."""
        if transfer.get("folder_id"):
            listing = self._get("/folder/list", {"id": transfer["folder_id"]})
            if not isinstance(listing, dict):
                return None
            return [(item.get("name") or _basename_of(item.get("link", "")),
                     item.get("link") or "")
                    for item in listing.get("content") or []
                    if isinstance(item, dict) and item.get("type") == "file"]
        if transfer.get("file_id"):
            item = self._get("/item/details", {"id": transfer["file_id"]})
            if not isinstance(item, dict):
                return None
            if item.get("link"):
                return [(item.get("name") or _basename_of(item["link"]),
                         item["link"])]
        return []


@dataclass(frozen=True)
class TorBoxConfig(DebridConfig):
    """TorBox's per-client submission options."""

    base_url: str = "https://api.torbox.app/v1/api"
    cached_only: bool = False
    seed_mode: str = ""
    allow_private: bool = False


class TorBox(DebridClient):
    """Submit torrents to TorBox and stage completed files by their job ID."""

    name = "TorBox"
    LEDGER = ".romarr-torbox.json"
    DEFAULT_URL = TorBoxConfig.base_url
    supports_torrent_file = True
    SEED_MODES = {"auto": "1", "seed": "2", "never": "3"}
    REFUSALS = {
        "DOWNLOAD_NOT_CACHED": "TorBox does not have this torrent cached.",
        "ACTIVE_LIMIT": "TorBox has no free download slots.",
        "DOWNLOAD_TOO_LARGE": "This torrent exceeds the TorBox account's size limit.",
        "COOLDOWN_LIMIT": "TorBox rate-limited this request; ROMarr has paused polling.",
        "RATE_LIMIT": "TorBox rate-limited this request; ROMarr has paused polling.",
        "TOO_MANY_REQUESTS": "TorBox rate-limited this request; ROMarr has paused polling.",
    }
    #: Reuse one `/torrents/mylist` listing across overlapping queue/import/stall sweeps.
    MYLIST_CACHE_TTL = 30.0

    def __init__(self, config, session=None):
        """Keep each submission's result on its calling thread."""
        super().__init__(config, session)
        self._submission = threading.local()
        self._mylist_lock = threading.Lock()
        self._mylist_cache: tuple[float, list[dict], bool] | None = None

    def _invalidate_poll_cache(self) -> None:
        lock = getattr(self, "_mylist_lock", None)
        if lock is not None:
            with lock:
                self._mylist_cache = None

    def _job_id_for_entry(self, entry) -> str:
        return self._job_id(self._entry_id(entry), entry)

    @property
    def last_job_id(self) -> str:
        """Queue identity from this thread's most recent submission."""
        return getattr(self._submission, "job_id", "")

    @property
    def last_error(self) -> str:
        """Credential-free explanation of this thread's last refusal."""
        return getattr(self._submission, "error", "")

    @property
    def allows_private_torrents(self) -> bool:
        """Whether the operator authorized private tracker metadata uploads."""
        return getattr(self._config, "allow_private", False) is True

    @staticmethod
    def _id(value) -> str:
        """Accept TorBox's integer IDs, including zero, as canonical strings."""
        ident = str(value)
        return ident if re.fullmatch(r"0|[1-9][0-9]{0,18}", ident) else ""

    def reachable(self) -> bool:
        """Verify the API key against the authenticated user endpoint."""
        if not self.configured:
            return False
        body = self._get("/user/me")
        return isinstance(body, dict) and body.get("success") is True

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        """Submit a magnet without handing TorBox an indexer or proxy URL."""
        self._submission.job_id = ""
        self._submission.error = ""
        if not magnet_or_url.lower().startswith("magnet:?"):
            self._submission.error = "TorBox requires a magnet or a locally fetched torrent file."
            return False
        return self._submit({"magnet": (None, magnet_or_url)})

    def add_torrent_file(self, torrent: bytes, *, save_path: str | None = None) -> bool:
        """Upload validated metainfo fetched by ROMarr."""
        from .indexers import torrent_is_private

        self._submission.job_id = ""
        self._submission.error = ""
        private = torrent_is_private(torrent)
        if private is None:
            self._submission.error = "TorBox needs a valid torrent file."
            return False
        if private and not self.allows_private_torrents:
            self._submission.error = "TorBox private tracker uploads are disabled."
            return False
        return self._submit({"file": ("romarr.torrent", torrent, "application/x-bittorrent")})

    selects_collection_files = True

    def add_magnet_selective(self, magnet: str, selected_file: str, *,
                             owned_selections=()) -> bool:
        """Send a collection magnet and fetch back only `selected_file`.

        TorBox caches or downloads the whole torrent on its side; ROMarr then
        downloads only the chosen file to the save path, so a MiNERVA row
        costs one game of local disk and bandwidth, not the collection.
        """
        del owned_selections
        self._submission.job_id = ""
        self._submission.error = ""
        wanted = self._selection_path(selected_file)
        if not wanted:
            self._submission.error = "the source did not provide a safe relative file path"
            return False
        if not str(magnet or "").lower().startswith("magnet:?"):
            self._submission.error = "file selection requires a magnet link"
            return False
        return self._submit({"magnet": (None, magnet)}, select=wanted)

    def _submit(self, files: dict, *, select: str = "") -> bool:
        """Submit one multipart request and record only TorBox-confirmed jobs."""
        if not self.configured:
            self._submission.error = "TorBox needs an API key and save path."
            return False
        if self._is_rate_limited():
            self._submission.error = self.REFUSALS["RATE_LIMIT"]
            return False
        data = {}
        seed = self.SEED_MODES.get(getattr(self._config, "seed_mode", ""))
        if seed:
            data["seed"] = seed
        if getattr(self._config, "cached_only", False):
            data["add_only_if_cached"] = "true"
        try:
            response = self._session.post(
                f"{self._config.base_url}/torrents/createtorrent",
                data=data, files=files, headers=self._headers(),
                timeout=self._request_timeout(), allow_redirects=False)
        except requests.RequestException:
            self._submission.error = "Could not reach TorBox to submit the torrent."
            return False
        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        code = body.get("error")
        if status == 429 or code in ("COOLDOWN_LIMIT", "RATE_LIMIT", "TOO_MANY_REQUESTS"):
            self._note_rate_limit(response)
        if not 200 <= status < 300 or body.get("success") is not True:
            label = self.REFUSALS.get(code) if isinstance(code, str) else None
            self._submission.error = label or f"TorBox rejected the torrent (HTTP {status})."
            return False
        self._clear_rate_limit()
        result = body.get("data")
        ident = self._id(result.get("torrent_id")) if isinstance(result, dict) else ""
        if not ident:
            self._submission.error = "TorBox confirmed the submission without a torrent ID."
            return False
        extra = {"staged_by_id": True}
        if select:
            extra["select"] = [select]
        if not self._remember(ident, **extra):
            self._submission.error = "TorBox accepted the torrent, but ROMarr could not save its job ID."
            return False
        self._submission.job_id = self._job_id(ident, extra)
        return True

    def _failed_job_id(self, entry) -> str:
        return self._job_id(self._entry_id(entry), entry)

    def _job_id(self, ident: str, entry) -> str:
        """Queue identity: one per selected file, since TorBox reuses the torrent id."""
        key = self._selection_key(entry)
        return f"torbox:{ident}:{key}" if key else f"torbox:{ident}"

    def _mylist_rows(self, needed_ids: set[str]) -> list[dict]:
        """Fetch `/torrents/mylist` with a short TTL cache so sweeps never hammer TorBox."""
        lock = getattr(self, "_mylist_lock", None)
        now = time.monotonic()
        if lock is not None:
            with lock:
                cached = getattr(self, "_mylist_cache", None)
            if cached is not None and (now - cached[0]) < self.MYLIST_CACHE_TTL:
                _, cached_rows, complete = cached
                if complete:
                    return list(cached_rows)
                cached_ids = {self._id(r.get("id")) for r in cached_rows if isinstance(r, dict)}
                if needed_ids <= cached_ids:
                    return list(cached_rows)
        limit = 1000
        collected: list[dict] = []
        found: set[str] = set()
        got_page = False
        complete = False
        for offset in range(0, 4 * limit, limit):
            body = self._get("/torrents/mylist", {"offset": offset, "limit": limit})
            rows = body.get("data") if isinstance(body, dict) and body.get("success") is True else None
            if not isinstance(rows, list):
                break
            got_page = True
            for row in rows:
                if isinstance(row, dict):
                    collected.append(row)
                    ident = self._id(row.get("id"))
                    if ident:
                        found.add(ident)
            if len(rows) < limit:
                complete = True
                break
            if needed_ids <= found or self._probe_timed_out() or self._is_rate_limited():
                break
        if got_page and lock is not None:
            with lock:
                self._mylist_cache = (time.monotonic(), list(collected), complete)
        return collected

    def _owned_torrents(self, *, skip_job_ids: set[str] | None = None):
        """Yield active ledger-owned torrents without polling already-imported jobs."""
        skip = skip_job_ids or set()
        mine: dict[str, list] = {}
        for entry in self._ours():
            if isinstance(entry, dict) and (entry.get("imported") or entry.get("failed")):
                continue
            if self._job_id_for_entry(entry) in skip:
                continue
            mine.setdefault(self._entry_id(entry), []).append(entry)
        if not mine:
            return
        for row in self._mylist_rows(set(mine)):
            ident = self._id(row.get("id")) if isinstance(row, dict) else ""
            if ident in mine:
                yield ident, row, mine.pop(ident)
            if not mine:
                return

    def completed(self, *, fetch=True, timeout: float | None = None) -> list[dict]:
        """Short-circuit remote polling when all active jobs are already staged on disk."""
        if not self.configured:
            return []
        if fetch and self._config.save_path:
            cached = self._cached_completed_rows()
            cached_ids = {str(r.get("id") or "") for r in cached.values() if r.get("id")}
            pending = [
                entry for entry in self._ours()
                if not (isinstance(entry, dict) and (entry.get("imported") or entry.get("failed")))
                and self._job_id_for_entry(entry) not in cached_ids
            ]
            if not pending:
                return list(cached.values())
        return super().completed(fetch=fetch, timeout=timeout)

    def _finished(self) -> list[_DebridJob]:
        """Return complete and present torrents whose file IDs can all be resolved."""
        out = []
        root = Path(self._config.save_path)
        for ident, torrent, entries in self._owned_torrents():
            if torrent.get("download_finished") is not True or torrent.get("download_present") is not True:
                continue
            all_files = torrent.get("files")
            if not isinstance(all_files, list) or not all_files:
                continue
            for entry in entries:
                if isinstance(entry, dict) and entry.get("failed"):
                    continue
                files = all_files
                key = self._selection_key(entry)
                if key:
                    files = [file for file in files if isinstance(file, dict)
                             and self._selected(entry, str(file.get("name") or ""))]
                    if not files:
                        # Finished, and the collection does not hold the file:
                        # it never will, so say so instead of waiting forever.
                        self._fail_selection(ident, entry)
                        continue
                links = [(ident, self._id(file.get("id")), file.get("short_name") or file.get("name") or "")
                         for file in files if isinstance(file, dict)]
                if len(links) != len(files) or any(not link[1] for link in links):
                    continue
                name = str(torrent.get("name") or ident)
                staged = f"torbox-{ident}-{key}" if key else f"torbox-{ident}"
                folder = (staged if isinstance(entry, dict) and entry.get("staged_by_id")
                          else self._job_folder_name(name, staged))
                try:
                    inside = (root / folder).resolve().is_relative_to(root.resolve())
                except (OSError, RuntimeError):
                    continue
                if not inside:
                    continue
                info_hash = str(torrent.get("hash") or "").lower()
                out.append(_DebridJob(name, links,
                                      info_hash if re.fullmatch(r"[0-9a-f]{40}", info_hash) else "",
                                      self._job_id(ident, entry), folder))
        return out

    def active_downloads(self) -> list[dict]:
        """Keep a live or paused owned TorBox download from being retired as stalled."""
        states = {"paused": "pausedDL", "queuedDL": "queuedDL", "stoppedDL": "stoppedDL",
                  "metaDL": "checkingDL", "checkingResumeData": "checkingDL",
                  "downloading": "downloading", "forcedDL": "forcedDL"}
        out = []
        if not self.configured:
            return out
        for ident, row, _ in self._owned_torrents():
            state = states.get(str(row.get("download_state") or ""))
            ready = row.get("download_finished") is True and row.get("download_present") is True
            if state or ready:
                out.append({"id": f"torbox:{ident}", "name": row.get("name") or ident,
                            "hash": str(row.get("hash") or ""), "state": state or "completed",
                            "progress": 1.0 if ready else 0.0,
                            "dlspeed": row.get("download_speed") or 0,
                            "num_seeds": row.get("seeds") or row.get("seeders") or 0})
        return out

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Read TorBox owned torrent progress, speed, and ETA within `deadline`."""
        if not self.configured:
            return {}
        states = {"paused": "pausedDL", "queuedDL": "queuedDL", "stoppedDL": "pausedDL",
                  "metaDL": "checkingDL", "checkingResumeData": "checkingDL",
                  "downloading": "downloading", "forcedDL": "downloading"}
        out: dict[str, dict] = {}
        prev = self._get_probe_deadline()
        if deadline is not None:
            self._set_probe_deadline(deadline)
        try:
            owned = list(self._owned_torrents())
        finally:
            self._set_probe_deadline(prev)
        for ident, row, _ in owned:
            state = states.get(str(row.get("download_state") or ""))
            ready = row.get("download_finished") is True and row.get("download_present") is True
            if not (state or ready):
                continue
            raw_pct = _finite(row.get("progress"))
            if ready:
                pct = 100.0
            elif raw_pct is not None:
                pct = round(max(0.0, min(100.0, raw_pct * 100.0 if raw_pct <= 1.0 else raw_pct)), 1)
            else:
                pct = 0.0
            speed = max(0, int(row.get("download_speed") or 0))
            total = max(0, int(row.get("size") or 0))
            eta_raw = _finite(row.get("eta"))
            out[f"torbox:{ident}"] = {
                "name": str(row.get("name") or ident)[:240],
                "hash": str(row.get("hash") or "").strip().lower(),
                "progress": pct,
                "eta": int(eta_raw) if eta_raw is not None and 0 < eta_raw < 8640000 else None,
                "speed": speed,
                "size": total if total > 0 else None,
                "downloaded": int(total * (pct / 100.0)) if total > 0 else None,
                "dl_state": "downloaded" if ready else (state or "downloading"),
            }
        return out

    def _resolve(self, link) -> tuple[str, str]:
        """Mint a short-lived CDN URL for the exact file, with ID zero preserved."""
        torrent_id, file_id, filename = link
        body = self._get("/torrents/requestdl", {
            "token": self._config.api_token,
            "torrent_id": torrent_id, "file_id": file_id,
        })
        url = body.get("data") if isinstance(body, dict) and body.get("success") is True else None
        if not isinstance(url, str) or not url.startswith("https://"):
            return "", ""
        leaf = os.path.basename(str(filename).replace("\\", "/")) or _basename_of(url)
        if not leaf.strip(" ."):
            return "", ""
        return leaf, url


class DebridLink(DebridClient):
    """Debrid-Link's seedbox, which links every file in the listing.

    One call does the whole of `_finished`: `seedbox/list` returns each
    torrent with its files and each file with a `downloadUrl`, so nothing has
    to be resolved afterwards and the base class's default `_resolve` is the
    right one.

    The envelope is `{"success": ..., "value": ...}` -- not `data`, which is
    what every other service in this file calls it.
    """

    name = "Debrid-Link"
    LEDGER = ".romarr-debridlink.json"
    DEFAULT_URL = "https://debrid-link.com/api/v2"
    DONE_STATE = "complete"

    @staticmethod
    def _value(body):
        if not body or not body.get("success"):
            return None
        return body.get("value")

    def reachable(self) -> bool:
        if not self.configured:
            return False
        return self._value(self._get("/account/infos")) is not None

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        value = self._value(self._post("/seedbox/add", {"url": magnet_or_url}))
        if not isinstance(value, dict) or not value.get("id"):
            log.warning("debrid-link rejected the torrent")
            return False
        self._remember(value["id"])
        return True

    def _finished(self) -> list[tuple[str, list]]:
        value = self._value(self._get("/seedbox/list")) or []
        mine = {self._entry_id(e) for e in self._ours()}
        out = []
        for torrent in value:
            if not isinstance(torrent, dict) or str(torrent.get("id")) not in mine:
                continue
            try:
                if float(torrent.get("downloadPercent") or 0) < 100:
                    continue
            except (TypeError, ValueError):
                continue
            links = [(entry.get("name") or _basename_of(entry.get("downloadUrl", "")),
                      entry.get("downloadUrl") or "")
                     for entry in torrent.get("files") or []
                     if isinstance(entry, dict)]
            out.append((torrent.get("name") or str(torrent.get("id")), links))
        return out


class Offcloud(DebridClient):
    """Offcloud's cloud downloads, and the archive that may not be one.

    A multi-file download is explored with `cloud/explore/<id>`, which returns
    a flat list of direct links. A single file has nothing to explore, and
    that call fails -- but the URL for it was in the answer to `cloud`, at
    add time, so it is written into the ledger there rather than guessed at
    from a URL pattern later.

    Authentication is a `key` parameter rather than a header, so `_headers`
    is deliberately empty and every call carries the key itself.
    """

    name = "Offcloud"
    LEDGER = ".romarr-offcloud.json"
    DEFAULT_URL = "https://offcloud.com/api"

    def _headers(self) -> dict:
        return {}

    def _key(self) -> dict:
        return {"key": self._config.api_token}

    def reachable(self) -> bool:
        if not self.configured:
            return False
        # There is no account endpoint that is not also an action, so the
        # proxy list -- which is read-only and always present -- stands in.
        body = self._post("/proxy", self._key())
        return body is not None

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        body = self._post("/cloud", {**self._key(), "url": magnet_or_url})
        if not body or not body.get("requestId"):
            # `not_available` is Offcloud saying the account lacks the add-on
            # for this kind of download, which is a billing answer, not a bug.
            log.warning("offcloud rejected the download: %s",
                        (body or {}).get("not_available")
                        or (body or {}).get("error"))
            return False
        self._remember(body["requestId"], name=body.get("fileName") or "",
                       url=body.get("url") or "")
        return True

    def _finished(self) -> list[tuple[str, list]]:
        """List completed Offcloud downloads from our ledger."""
        out = []
        for entry in self._ours():
            if self._probe_timed_out():
                break
            ident = self._entry_id(entry)
            body = self._post("/cloud/status",
                              {**self._key(), "requestId": ident}) or {}
            status = body.get("status")
            if isinstance(status, dict):
                name = status.get("fileName") or ""
                state = str(status.get("status", ""))
            else:
                name, state = "", str(status or "")
            if state.lower() != "downloaded":
                continue
            stored = entry if isinstance(entry, dict) else {}
            name = name or stored.get("name") or ident
            links = self._get(f"/cloud/explore/{ident}", self._key())
            if not isinstance(links, list) or not links:
                links = [stored.get("url")] if stored.get("url") else []
            out.append((name, [link for link in links if link]))
        return out


class PutIo(DebridClient):
    """put.io, whose finished transfers leave the transfer list.

    `transfers/list` holds what is still in flight; a transfer that completed
    a while ago is simply not in it any more. So `_finished` asks for each of
    our transfers by id instead of filtering a list, which is also the only
    way to learn its `file_id` afterwards.

    A file's URL is minted on request and is single-use, so `_resolve` asks
    for one per file at the moment it is needed.
    """

    name = "put.io"
    LEDGER = ".romarr-putio.json"
    DEFAULT_URL = "https://api.put.io/v2"
    DONE_STATE = "COMPLETED"

    def reachable(self) -> bool:
        if not self.configured:
            return False
        body = self._get("/account/info")
        return bool(body and body.get("info"))

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        body = self._post("/transfers/add", {"url": magnet_or_url})
        transfer = (body or {}).get("transfer") or {}
        if not transfer.get("id"):
            log.warning("put.io rejected the transfer")
            return False
        self._remember(transfer["id"])
        return True

    def _finished(self) -> list[tuple[str, list]]:
        """List completed put.io transfers from our ledger."""
        out = []
        for entry in self._ours():
            if self._probe_timed_out():
                break
            ident = self._entry_id(entry)
            transfer = (self._get(f"/transfers/{ident}") or {}).get("transfer") or {}
            if str(transfer.get("status", "")).upper() != "COMPLETED":
                continue
            file_id = transfer.get("file_id")
            if not file_id:
                continue
            name = transfer.get("name") or str(ident)
            files, complete = self._collect_files(file_id)
            if not complete:
                if self._probe_timed_out():
                    break
                continue
            out.append((name, files))
        return out

    def _collect_files(self, file_id) -> tuple[list, bool]:
        """Collect all files under `file_id` together with traversal completeness."""
        if self._probe_timed_out():
            return [], False
        listing = self._get("/files/list", {"parent_id": file_id})
        if not isinstance(listing, dict):
            return [], False
        rows = listing.get("files")
        if not rows:
            # Either a single file, or a folder that is genuinely empty. Ask
            # for the thing itself and let its own type say which -- returning
            # an empty folder as a file produces a download that always fails.
            resp = self._get(f"/files/{file_id}")
            if not isinstance(resp, dict):
                return [], False
            item = resp.get("file") or {}
            if not item.get("id") or item.get("file_type") == "FOLDER":
                return [], True
            return [(item.get("name") or "", item["id"])], True
        out = []
        for item in rows:
            if self._probe_timed_out():
                return [], False
            if not isinstance(item, dict) or not item.get("id"):
                continue
            if item.get("file_type") == "FOLDER":
                sub_files, sub_ok = self._collect_files(item["id"])
                if not sub_ok:
                    return [], False
                out.extend(sub_files)
            else:
                out.append((item.get("name") or "", item["id"]))
        return out, True

    def _files_under(self, file_id) -> list:
        """Every file below this id, folders walked.

        A single-file transfer's `file_id` IS the file, and a multi-file one's
        is the folder it was put in -- `files/list` tells the two apart by the
        `file_type` of what it lists.
        """
        files, complete = self._collect_files(file_id)
        return files if complete else []

    def _resolve(self, link) -> tuple[str, str]:
        filename, file_id = link
        body = self._get(f"/files/{file_id}/url")
        url = (body or {}).get("url")
        if not url:
            return "", ""
        return filename or _basename_of(url), url


class Linksnappy(DebridClient):
    """Linksnappy, which authenticates with an account and starts by hand.

    Two things separate it from every other service here.

    **There is no API key.** `AUTHENTICATE` takes the account's username and
    password and answers with a session cookie that the rest of the calls
    ride on, so the session -- not a header -- is what carries the
    credential.

    **Adding is not starting.** `ADDMAGNET` registers the torrent and leaves
    it stopped; `START` needs a folder id from `FOLDERLIST` before anything
    downloads. Skipping that is the same trap as Real-Debrid's file
    selection: the add succeeds, nothing ever finishes, and nothing says why.

    Everything is wrapped in `{"status": "OK", "error": false, "return": ...}`
    and an error arrives with HTTP 200, so the envelope is what gets checked.
    """

    name = "Linksnappy"
    LEDGER = ".romarr-linksnappy.json"
    DEFAULT_URL = "https://linksnappy.com/api"
    DONE_STATE = "FINISHED"

    def __init__(self, config, session: requests.Session | None = None):
        super().__init__(config, session)
        self._authed = False

    @property
    def configured(self) -> bool:
        return bool(self._config.username and self._config.password
                    and self._config.save_path)

    def _headers(self) -> dict:
        return {}

    @staticmethod
    def _returned(body):
        if not body or body.get("status") != "OK" or body.get("error"):
            return None
        return body.get("return")

    def _login(self) -> bool:
        if self._authed:
            return True
        body = self._get("/AUTHENTICATE", {"username": self._config.username,
                                           "password": self._config.password})
        self._authed = bool(body) and str(body.get("status")) == "OK"
        if not self._authed:
            log.warning("linksnappy rejected the account credentials")
        return self._authed

    def _call(self, path: str, params: dict | None = None):
        if not self._login():
            return None
        return self._returned(self._get(path, params))

    def reachable(self) -> bool:
        return bool(self.configured and self._login())

    def add(self, magnet_or_url: str, *, save_path: str | None = None) -> bool:
        if not self.configured:
            return False
        if not magnet_or_url.startswith("magnet:"):
            # ADDURL exists but answers with a differently shaped body keyed
            # by filename; magnets are what indexers hand out and what this
            # reads. Saying so beats parsing a shape nobody tested.
            log.warning("linksnappy only accepts magnets; got a %s link",
                        magnet_or_url.split(":", 1)[0])
            return False
        rows = self._call("/torrents/ADDMAGNET", {"magnetlinks": magnet_or_url})
        first = rows[0] if isinstance(rows, list) and rows else {}
        torrent_id = first.get("torrentid") if isinstance(first, dict) else None
        if not torrent_id:
            log.warning("linksnappy rejected the magnet: %s",
                        (first or {}).get("error"))
            return False
        folder_id = self._folder()
        if folder_id is None:
            return False
        self._call("/torrents/START", {"tid": torrent_id, "fid": folder_id})
        self._remember(torrent_id)
        return True

    def _folder(self):
        """The account's root folder id, which START will not work without."""
        folders = self._call("/torrents/FOLDERLIST")
        for row in folders or []:
            if isinstance(row, dict) and row.get("type") == "root":
                return row.get("id")
        log.warning("linksnappy has no root folder to start the torrent into")
        return None

    def _finished(self) -> list[tuple[str, list]]:
        """List completed Linksnappy torrents from our ledger."""
        out = []
        for entry in self._ours():
            if self._probe_timed_out():
                break
            ident = self._entry_id(entry)
            status = self._call("/torrents/STATUS", {"tid": ident}) or {}
            if str(status.get("status", "")).upper() != "FINISHED":
                continue
            files = self._call("/torrents/FILES", {"id": ident})
            if files is None:
                continue
            out.append((status.get("name") or ident, _linksnappy_files(files)))
        return out


def _linksnappy_files(node) -> list[tuple[str, str]]:
    """Every downloadable file in a Linksnappy FILES answer.

    The answer is a nested mapping rather than a list, and only the leaves
    carry `downloadLink`, so it is walked rather than iterated.
    """
    out = []
    if isinstance(node, dict):
        if node.get("downloadLink"):
            link = node["downloadLink"]
            out.append((node.get("filename") or node.get("name")
                        or _basename_of(link), link))
        else:
            for value in node.values():
                out.extend(_linksnappy_files(value))
    elif isinstance(node, list):
        for value in node:
            out.extend(_linksnappy_files(value))
    return out


#: Every debrid service, by the type name stored in its configuration. A table
#: rather than a chain of branches in build_client because these eight differ
#: in nothing an operator types -- only in the class that reads it -- and a
#: ninth should be one line here and one entry in CLIENT_TYPES.
DEBRID_CLIENTS = {
    "realdebrid": RealDebrid,
    "alldebrid": AllDebrid,
    "premiumize": Premiumize,
    "torbox": TorBox,
    "debridlink": DebridLink,
    "offcloud": Offcloud,
    "putio": PutIo,
    "linksnappy": Linksnappy,
}


# ------------------------------------------------------------- blackhole ----


@dataclass(frozen=True)
class BlackholeConfig:
    drop_path: str = ""       # where the .torrent or .nzb is written
    watch_path: str = ""      # where the client leaves what it finished
    mode: str = "torrent"     # "torrent" | "usenet"
    magnet_extension: str = ".magnet"
    #: Seconds a finished item must sit untouched before it is reported.
    settle: float = 60.0
    base_url: str = ""        # nothing to connect to; the status row reads it
    timeout: int = 30


class Blackhole:
    """A watched directory, for every client ROMarr does not speak.

    There is no API here and nothing to connect to. ROMarr writes the .torrent
    or the .nzb into a folder, somebody else's client picks it up, and what it
    finishes appears in another folder. That is the entire protocol -- which
    is exactly why it earns its place: it is the answer for a client nobody
    has written a driver for, including one that has not been released yet.

    Three decisions worth knowing about.

    **The file is named after the release.** Not after whatever the indexer
    called it: the importer matches a finished download to its queue row by
    the release title, and a file named `1234.torrent` matches nothing.

    **A magnet is written as a one-line `.magnet` file.** It has no file to
    write otherwise. Not every client reads those; the ones that do not need a
    torrent URL from the indexer instead, and the field help says so, because
    a file that sits in a folder for ever is a worse answer than a refusal.

    **Anything modified in the last `settle` seconds is ignored.** The writer
    is somebody else's process and nothing tells us when it has finished.
    Importing a file that is still growing produces a truncated ROM that looks
    for all the world like a bad dump.
    """

    #: See hand_off. This is the client where it matters most -- the name is
    #: the only thing that survives the trip through a folder.
    TAKES_NAME = True

    def __init__(self, config: BlackholeConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        #: What reachable() last found out, for the status page.
        self.detail = ""
        self._added = threading.local()

    #: The GrabRefusal from the last `add` on this thread, or None (usenet mode).
    @property
    def last_refusal(self) -> GrabRefusal | None:
        return getattr(self._added, "refusal", None)

    #: Whether the last `add` on this thread fetched an NZB (usenet mode).
    @property
    def last_fetched_nzb(self) -> bool:
        return getattr(self._added, "fetched", False)

    @property
    def protocol(self) -> str:
        return "usenet" if self._config.mode == "usenet" else "torrent"

    @property
    def name(self) -> str:
        return ("Usenet Blackhole" if self.protocol == "usenet"
                else "Torrent Blackhole")

    @property
    def extension(self) -> str:
        return ".nzb" if self.protocol == "usenet" else ".torrent"

    @property
    def configured(self) -> bool:
        return bool(self._config.drop_path and self._config.watch_path)

    def reachable(self) -> bool:
        """Both folders exist and can be written to.

        There is nothing else to test. A blackhole whose drop folder is not
        writable fails at grab time with an OSError nobody sees, so the check
        that matters is done here where it can be reported.
        """
        if not self.configured:
            self.detail = "both folders must be set"
            return False
        for role, path in (("drop", self._config.drop_path),
                           ("watch", self._config.watch_path)):
            try:
                Path(path).mkdir(parents=True, exist_ok=True)
            except OSError as err:
                self.detail = f"{role} folder is not usable: {err.strerror}"
                return False
        self.detail = (f"drops {self.extension} into {self._config.drop_path}, "
                       f"imports from {self._config.watch_path}")
        return True

    def add(self, url: str, *, name: str = "") -> bool:
        self._added.refusal = None
        self._added.fetched = False
        if not self.configured:
            return False
        stem = _safe_stem(name) or _safe_stem(_basename_of(url)) or "romarr"
        try:
            folder = Path(self._config.drop_path)
            folder.mkdir(parents=True, exist_ok=True)
            if str(url or "").lower().startswith("magnet:"):
                payload = url.encode("utf-8")
                destination = folder / f"{stem}{self._config.magnet_extension}"
            elif self.protocol == "usenet":
                # The fetch SABnzbd, NZBGet and NZBVortex use: the indexer's
                # refusal is reported, and only an NZB is written, never an
                # error page the watching client would fail on.
                try:
                    payload = _fetch_nzb_for_upload(self._session, url,
                                                    timeout=self._config.timeout,
                                                    client_name="usenet blackhole")
                except NzbDownloadRefused as refused:
                    self._added.refusal = refused.refusal
                    return False
                if payload is None:
                    return False
                self._added.fetched = True
                destination = folder / f"{stem}{self.extension}"
            else:
                response = self._session.get(url, timeout=self._config.timeout)
                response.raise_for_status()
                payload = response.content
                destination = folder / f"{stem}{self.extension}"
        except requests.RequestException as err:
            # Never the URL itself: an indexer's key is in it.
            log.warning("could not fetch the release for the blackhole: %s",
                        err.__class__.__name__)
            return False
        except OSError as err:
            log.warning("blackhole drop folder is not writable: %s", err)
            return False
        # Written beside and renamed into place, because the whole point of
        # the folder is that something else is watching it -- and a watcher
        # that reads a half-written .torrent reports a corrupt file.
        partial = destination.with_suffix(destination.suffix + ".partial")
        try:
            partial.write_bytes(payload)
            partial.replace(destination)
        except OSError as err:
            log.warning("could not write into the blackhole: %s", err)
            return False
        return True

    def completed(self) -> list[dict]:
        if not self.configured:
            return []
        watched = Path(self._config.watch_path)
        try:
            entries = sorted(watched.iterdir())
        except OSError:
            return []
        cutoff = time.time() - float(self._config.settle)
        out = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.suffix.lower() in IN_PROGRESS_SUFFIXES:
                continue
            try:
                if entry.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            out.append({"name": entry.stem if entry.is_file() else entry.name,
                        "content_path": str(entry),
                        "save_path": str(watched), "state": "done"})
        return out


#: Suffixes every torrent and usenet client uses for a file it is still
#: writing. Present so a settle window that is too short does not import one.
IN_PROGRESS_SUFFIXES = {".part", ".partial", ".!qb", ".tmp", ".crdownload", ".bts"}


def _safe_stem(name: str) -> str:
    """A release title reduced to something safe to be a filename.

    A title arrives from an indexer, which makes it somebody else's text: it
    is not allowed to contain a path separator, and on Windows it is not
    allowed to contain the handful of characters that make a file unopenable.
    """
    stem = os.path.basename(str(name or "").replace("\\", "/"))
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", stem).strip(" .")
    return stem[:180]


# ------------------------------------------------------------ ROM sites ----
#
# Everything above this line hands a URL to somebody else's daemon and lets it
# do the fetching. The ROM sites do not work that way: they serve files over
# ordinary HTTP, there is no torrent and no NZB, and the thing that has to
# fetch the bytes is ROMarr.
#
# Two modes, because the sites divide cleanly into two kinds and only one of
# them needs anything heavy:
#
#   * `direct` -- the site serves a URL. A GET fetches it. Faster, cheaper,
#     no dependencies, and the default: a plugin asks for a browser only when
#     plain HTTP genuinely cannot answer.
#   * `browser` -- the download is a form POST carrying a per-render token, or
#     a link that only exists after the page's JavaScript has run. Vimm's Lair
#     is the case that made this necessary. A real headless Chromium loads the
#     real page and clicks the real control; see browser.py, which also
#     documents at length what this is not allowed to become.
#
# A site that can only be downloaded from by solving a CAPTCHA, defeating a
# challenge, forging a header or breaking a login is reported as unavailable,
# with the reason, and its plugin stays catalogue-only. That is the finished
# answer for such a site, not a gap.

#: Who we say we are. No version in it, deliberately: downloaders.py cannot
#: import app.py without a cycle, and a version constant duplicated here would
#: be wrong the first time one of them changed. The URL is the part that
#: matters to an operator reading their access log -- it tells them what
#: visited and where to complain.
SITE_USER_AGENT = "ROMarr (+https://github.com/BlizzHacker/romarr)"

#: Seconds between requests to one host, when robots.txt does not ask for
#: more. Five is slower than any human browsing and that is the point: this
#: fetches whole ROMs from small sites run by hobbyists.
SITE_DELAY = 5.0

#: Statuses worth waiting out. 429 and 503 both mean "later", and the server
#: usually says how much later in Retry-After.
SITE_RETRY = (429, 503)

#: The one that means stop. A 403 is a refusal, and retrying a refusal --
#: or dressing the request up until it stops being refused -- is the
#: behaviour this whole module exists to not have.
SITE_FORBIDDEN = 403


class SitePolicy:
    """robots.txt, one request at a time, and a real gap between them.

    Separate from the client because being a good guest is a property of the
    fetching, not of the mode: the browser lane loads pages from the same
    small servers the direct lane does, and it would be absurd for one of them
    to honour a crawl-delay and the other to ignore it.

    The clock is per host. A shared one would make two sites wait for each
    other for no reason, and a global "one request per five seconds" is not
    what anybody's robots.txt asked for.
    """

    #: Reading robots.txt must never cost as much as reading a ROM.
    ROBOTS_TIMEOUT = 10

    def __init__(self, *, user_agent: str = SITE_USER_AGENT,
                 delay: float = SITE_DELAY,
                 session: requests.Session | None = None, sleeper=None):
        self.user_agent = user_agent
        self.delay = float(delay)
        self._session = session or requests.Session()
        self._sleep = sleeper or time.sleep
        self._robots: dict[str, object] = {}
        self._last: dict[str, float] = {}

    @staticmethod
    def _host(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _rules(self, url: str):
        """This host's robots.txt, fetched once and kept.

        A network failure or a 5xx is treated as a refusal, which is what
        RFC 9309 asks for: a site whose robots.txt cannot be read has not
        given permission, and guessing that it would have is exactly the
        assumption a polite client does not get to make. A 404 is the
        opposite -- it is a site saying it has no rules.
        """
        host = self._host(url)
        if host in self._robots:
            return self._robots[host]
        parser = RobotFileParser()
        try:
            response = self._session.get(
                f"{host}/robots.txt", timeout=self.ROBOTS_TIMEOUT,
                headers={"User-Agent": self.user_agent})
        except requests.RequestException as err:
            log.warning("robots.txt for %s could not be read: %s", host,
                        type(err).__name__)
            self._robots[host] = None
            return None
        if response.status_code >= 500:
            self._robots[host] = None
            return None
        if response.status_code >= 400:
            parser.parse([])          # no rules is not the same as no answer
        else:
            parser.parse(response.text.splitlines())
        self._robots[host] = parser
        return parser

    def allowed(self, url: str) -> tuple[bool, str]:
        """Whether robots.txt permits this fetch, and why not when it does not."""
        rules = self._rules(url)
        if rules is None:
            return False, ("robots.txt could not be read, so this site has "
                           "given no permission to fetch from it")
        if not rules.can_fetch(self.user_agent, url):
            return False, "robots.txt disallows this path"
        return True, ""

    def wait(self, url: str) -> None:
        """Sleep until this host's turn comes round.

        The site's own crawl-delay wins when it is longer than ours; a site
        that asks for ten seconds gets ten, not five.
        """
        host = self._host(url)
        gap = self.delay
        rules = self._robots.get(host)
        asked = None
        if rules is not None:
            try:
                asked = rules.crawl_delay(self.user_agent)
            except Exception:
                asked = None
        if asked:
            gap = max(gap, float(asked))
        previous = self._last.get(host)
        now = time.monotonic()
        if previous is not None and now - previous < gap:
            self._sleep(gap - (now - previous))
        self._last[host] = time.monotonic()


@dataclass(frozen=True)
class SiteConfig:
    save_path: str
    mode: str = "direct"              # "direct" | "browser"
    #: A browser running somewhere else: `ws://` for a playwright run-server,
    #: `http://` for a bare debugging port. Empty means launch one here. Named
    #: base_url because that is the field every other client in this module
    #: carries and the status row reads by that name.
    base_url: str = ""
    #: Where an `http://` browser writes its downloads, as it sees the path.
    #: Needed only for that one shape, and only when the two hosts share a
    #: directory -- see browser._keep, which explains why ws:// does not need
    #: it and http:// cannot do without it.
    remote_download_dir: str = ""
    user_agent: str = SITE_USER_AGENT
    delay: float = SITE_DELAY
    timeout: int = 120
    #: How many files to fetch per sweep. One, deliberately: these are small
    #: sites, and a parallel downloader is the difference between a guest and
    #: a problem.
    max_active: int = 1


#: One lock per ledger file, shared by every client object that points at it.
#: Settings rebuild clients, so two instances can name the same directory; a
#: per-instance lock would not stop them overwriting each other (#510).
_LEDGER_LOCKS: dict[str, threading.Lock] = {}
_LEDGER_LOCKS_GUARD = threading.Lock()
#: Ledger rows a sweep has taken out to fetch, so an overlapping sweep does
#: not fetch the same job again while the first is still downloading it.
_LEDGER_IN_FLIGHT: set[tuple] = set()
#: The rows being fetched this moment. A sweep takes out several and fetches
#: them in turn, so a row in flight may still be waiting.
_LEDGER_FETCHING: set[tuple] = set()


def _without_url_secrets(text: str) -> str:
    """`text` with the login and query string cut from every URL in it.

    A refused connection names only the path ("with url: /file?apikey=..."),
    so a query is cut after any path, not only after a whole address.
    """
    def without_query(word: re.Match) -> str:
        """The word up to the first "?" after a slash, when a query follows it."""
        token = word[0]
        slash = token.find("/")
        if slash == -1:
            return token
        mark = token.find("?", slash + 1)
        if mark == -1:
            return token
        # A quote can be part of the query, so only one that ends the word is kept.
        ends = len(token.rstrip("'\""))
        return token[:mark] + token[ends:] if mark + 1 < ends else token

    text = re.sub(r"(?i)(https?://)[^/\s]*@", r"\1", text)
    # Each word is read once, so a hostile message cannot make this slow.
    return re.sub(r"\S+", without_query, text)


def _ledger_key(row: dict) -> tuple:
    """A row's identity across re-reads: its id, or url+time for old ledgers."""
    if row.get("id"):
        return ("id", str(row["id"]))
    return ("url", str(row.get("url") or ""), str(row.get("at") or ""))


class _LedgerClient:
    """The on-disk job ledger shared by the Direct HTTP and ROM Hub lanes.

    Every read-modify-write of the ledger happens under one lock per file.
    A sweep takes its jobs out under the lock, fetches them outside it (a
    fetch can take minutes), then re-reads and writes back only the rows it
    touched, so a grab accepted during the fetch survives the write (#510).
    """

    LEDGER = ""
    _LEDGER_LABEL = "download"
    _told = threading.local()

    @property
    def unrecorded(self) -> str:
        """Why the last `add` on this thread could not note its job, or "". Not the release's fault."""
        return getattr(self._told, "why", "")

    def _ledger_path(self) -> Path:
        return Path(self._config.save_path) / self.LEDGER

    def _ledger_lock(self) -> threading.Lock:
        """The process-wide lock for this ledger file."""
        try:
            key = str(self._ledger_path().resolve())
        except OSError:
            key = str(self._ledger_path())
        with _LEDGER_LOCKS_GUARD:
            return _LEDGER_LOCKS.setdefault(key, threading.Lock())

    def _read(self) -> list[dict]:
        """Every job. Raises `LedgerUnreadable` rather than report none."""
        return [r for r in read_ledger(self._ledger_path(), list) if isinstance(r, dict)]

    def _write(self, rows: list[dict]) -> bool:
        """Replace the ledger atomically. False (and a warning) if it failed."""
        path = self._ledger_path()
        partial = path.with_name(path.name + ".partial")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(rows, indent=1), encoding="utf-8")
            retry_sharing(lambda: partial.replace(path))
        except OSError as err:
            log.warning("could not record the %s download queue: %s",
                        self._LEDGER_LABEL, err)
            return False
        return True

    def fetch_again(self, content_path: str, why: str) -> bool:
        """Fetch a finished job's file again, from scratch; True if that will happen.

        For a file that arrived damaged: a short or cut-off transfer, which
        nothing on this lane can tell from a complete one. The damaged copy is
        removed, under the ledger lock and before the job is pending again, so
        the download starts over instead of resuming it and nothing fetched
        meanwhile is touched. Only one file in this lane's own folder is ever
        removed; a job that delivered a folder, or a copy that cannot be
        removed, is not fetched again (False).
        """
        try:
            target = Path(content_path).resolve()
            folder = Path(self._config.save_path).resolve()
        except (OSError, RuntimeError):
            return False
        if not target.is_relative_to(folder) or target == folder:
            return False
        with self._ledger_lock():
            try:
                rows = self._read()
            except LedgerUnreadable:
                return False
            found = [r for r in rows if r.get("state") == "done" and r.get("file")
                     and Path(r["file"]).resolve() == target]
            if not found:
                return False
            try:
                if target.is_symlink() or not target.is_file():
                    return False
                target.unlink()
            except OSError as err:
                log.warning("could not remove the damaged download %s: %s", target.name, err)
                return False
            for row in found:
                row.update(state="pending", detail=why, file="")
            return self._write(rows)

    def _append_job(self, url: str, row: dict) -> bool:
        """Record a job unless the same URL is already queued or done.

        Returns False when the ledger could not be read or written, so the
        grab fails where the operator can see it instead of leaving a queue row
        with no job behind it (#510), or a ledger with no other jobs in it.
        """
        with self._ledger_lock():
            try:
                rows = self._read()
            except LedgerUnreadable as err:
                self._told.why = f"the job could not be recorded: {err}"
                log.warning("%s", self._told.why)
                return False
            if any(r.get("url") == url and r.get("state") in ("pending", "done")
                   for r in rows):
                # Already queued or already here: the caller got what it asked for.
                return True
            row.setdefault("id", uuid.uuid4().hex)
            rows.append(row)
            if self._write(rows):
                return True
            self._told.why = f"the job could not be recorded: {self.LEDGER} could not be written"
            return False

    def active_downloads(self) -> list[dict]:
        """Jobs still waiting their turn or being fetched, as active downloads.

        This lane fetches `max_active` files per sweep, one by default, so a
        job can wait hours behind others with nothing wrong. Without this the
        stalled-download sweep saw a queued job as neither active nor
        complete, called it stalled three hours after the grab, and
        blocklisted a release that had simply not been reached yet.
        """
        return [{"name": str(r.get("name") or ""), "state": "queued",
                 "worker_active": True, "progress": 0.0}
                for r in self._read() if r.get("state") == "pending"]

    def _job_per_title(self) -> dict[str, dict]:
        """The job that speaks for each release title.

        A title grabbed again has several: one still pending speaks for it,
        otherwise the newest does.
        """
        jobs: dict[str, dict] = {}
        for row in self._read():
            title = str(row.get("name") or "")
            if title and (row.get("state") == "pending"
                          or jobs.get(title, {}).get("state") != "pending"):
                jobs[title] = row
        return jobs

    def failed_titles(self) -> dict[str, dict]:
        """Why each failed release failed (`detail`) and when it was queued (`at`)."""
        return {title: {"detail": _without_url_secrets(str(row.get("detail") or "")),
                        "at": str(row.get("at") or "")}
                for title, row in self._job_per_title().items() if row.get("state") == "failed"}

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Where each job stands, for the queue page; no percentage is known.

        Keyed by release title, the only identity a queue row shares with a
        job here.
        """
        out: dict[str, dict] = {}
        for title, row in self._job_per_title().items():
            state = row.get("state")
            if state == "pending":
                shown = "downloading" if _ledger_key(row) in _LEDGER_FETCHING else "queuedDL"
            else:
                shown = {"done": "downloaded", "failed": "error"}.get(str(state), "unknown")
            out[title] = {"_romarr_exact_title": True, "dl_state": shown,
                          "dl_detail": _without_url_secrets(str(row.get("detail") or ""))[:300]
                          if state == "failed" else ""}
        return out

    def _merge(self, updates: dict[tuple, dict]) -> list[dict]:
        """Apply `updates` to the current ledger by row identity, under the lock."""
        with self._ledger_lock():
            rows = self._read()
            changed = False
            for row in rows:
                new = updates.get(_ledger_key(row))
                if new is not None:
                    row.update(new)
                    changed = True
            if changed:
                self._write(rows)
            return rows

    def fetch_pending(self) -> int:
        """Fetch up to `max_active` pending jobs not already in flight.

        Safe to call from a dedicated background worker while `ImportCompleted`
        or `MissingGameSearch` is busy, because `_LEDGER_IN_FLIGHT` under
        `_ledger_lock()` prevents two callers from fetching the same row (#918).
        Returns the number of jobs fetched in this batch.
        """
        if not self.configured:
            return 0
        limit = max(1, int(getattr(self._config, "max_active", 1) or 1))
        picked: list[dict] = []
        with self._ledger_lock():
            rows = self._read()
            for row in rows:
                if len(picked) >= limit:
                    break
                key = _ledger_key(row)
                if row.get("state") != "pending" or key in _LEDGER_IN_FLIGHT:
                    continue
                _LEDGER_IN_FLIGHT.add(key)
                picked.append(dict(row))
        if not picked:
            return 0
        updates: dict[tuple, dict] = {}
        try:
            for job in picked:
                _LEDGER_FETCHING.add(_ledger_key(job))
                try:
                    self._run(job)
                finally:
                    _LEDGER_FETCHING.discard(_ledger_key(job))
                updates[_ledger_key(job)] = {
                    k: job[k] for k in ("state", "detail", "file") if k in job}
        finally:
            try:
                self._merge(updates)
            finally:
                with self._ledger_lock():
                    for job in picked:
                        _LEDGER_IN_FLIGHT.discard(_ledger_key(job))
        return len(picked)

    def completed(self, *, fetch=True) -> list[dict]:
        """Fetch what is pending, then report everything already here.

        Reports rather than pops: the importer sweeps repeatedly and decides
        for itself what it has already taken, exactly as it does with a
        torrent that stays in qBittorrent after finishing.
        """
        if not self.configured:
            return []
        if fetch:
            self.fetch_pending()
        with self._ledger_lock():
            rows = self._read()
        out = []
        vanished: dict[tuple, dict] = {}
        for row in rows:
            if row.get("state") != "done" or not row.get("file"):
                continue
            path = Path(row["file"])
            if not path.exists():
                # Done, but the staged file is gone before import: say so on
                # the row rather than letting it drop out of reporting (#225).
                log.warning("%s: staged file for %r disappeared before import",
                            getattr(self, "name", "download"), row.get("name") or path.name)
                vanished[_ledger_key(row)] = row["file"]
                continue
            out.append({
                "name": row.get("name") or path.name,
                "content_path": str(path),
                "save_path": str(path.parent),
                "state": "done",
            })
        if vanished and fetch:
            # Only the import sweep persists this; a queue preview
            # (fetch=False) never writes the ledger.
            self._mark_vanished(vanished)
        return out

    def _mark_vanished(self, vanished: dict[tuple, str]) -> None:
        """Fail each row whose finished file disappeared before import.

        Checked again under the ledger lock, in the same section as the write:
        a row is failed only while it is still done, still names the same file,
        and that file is still missing. A row `fetch_again` has just put back
        to pending (it removed the damaged copy itself) is left alone.
        """
        with self._ledger_lock():
            try:
                rows = self._read()
            except LedgerUnreadable:
                return
            changed = False
            for row in rows:
                file = vanished.get(_ledger_key(row))
                if (file is None or row.get("state") != "done" or row.get("file") != file
                        or Path(file).exists()):
                    continue
                row.update(state="failed", detail="the downloaded file disappeared before it was imported")
                changed = True
            if changed:
                self._write(rows)


class SiteDownloader(_LedgerClient):
    """A ROM site as a download client.

    Shaped like every other client here -- configured / reachable / add /
    completed -- so nothing else in ROMarr needs to know a file arrived over
    HTTP rather than BitTorrent.

    `add` records the job and returns; `completed` does the fetching and then
    reports what is on disk. That is the Real-Debrid shape rather than a
    thread pool, and for the same reason: the import sweep already runs on a
    timer, an HTTP handler must not block for the length of a ROM download,
    and a queue that survives a restart has to be on disk anyway.
    """

    #: This client can label a job with the release title -- see hand_off.
    #: It matters more here than anywhere else: the importer matches a
    #: finished download to its queue row by that title, and a file named by
    #: the site rather than by the release would never match.
    TAKES_NAME = True

    #: The ledger of what this client was asked for and what it has fetched.
    #: Beside the downloads rather than in ROMarr's settings so that moving
    #: the download directory moves its queue with it.
    LEDGER = ".romarr-sites.json"

    def __init__(self, config: SiteConfig, session: requests.Session | None = None,
                 policy: SitePolicy | None = None, driver=None):
        self._config = config
        self._session = session or requests.Session()
        self._policy = policy or SitePolicy(
            user_agent=config.user_agent, delay=config.delay,
            session=self._session)
        # Injected by the tests; live use imports browser.py lazily so an
        # install without the driver never pays for it.
        self._driver = driver
        #: Hosts that answered 403. Remembered for the life of the process so
        #: a refusal is not re-asked once a minute for the rest of the day.
        self._forbidden: set[str] = set()
        #: What reachable() last found out, for the status page.
        self.detail = ""
        #: The estate's remote path mappings, needed to find a file an
        #: `http://` browser wrote on another host. Set after construction
        #: rather than carried on the config because the table is a property
        #: of the install, not of this client row -- the same list already
        #: translates every other client's completed paths.
        self.path_mappings: list | tuple = ()

    # -- identity ----------------------------------------------------------

    @property
    def protocol(self) -> str:
        """The mode is the protocol.

        A release from a plugin that needs a click is not the same kind of
        thing as one that is a URL, and routing them through `pick_client`
        keeps that distinction where every other routing decision already
        lives. It also means a site needing a browser on an install without
        one fails as "no download client configured for browser", which names
        the missing piece, instead of failing inside a driver import.
        """
        return "browser" if self._config.mode == "browser" else "direct"

    @property
    def name(self) -> str:
        return "Headless Browser" if self.protocol == "browser" else "Direct HTTP"

    @property
    def configured(self) -> bool:
        return bool(self._config.save_path)

    def reachable(self) -> bool:
        if not self.configured:
            self.detail = "no download directory set"
            return False
        root = Path(self._config.save_path)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            self.detail = f"download directory is not writable: {err.strerror}"
            return False
        if self.protocol != "browser":
            self.detail = f"downloads land in {root}"
            return True
        ok, why = self._availability()
        self.detail = why
        return ok

    def _availability(self) -> tuple[bool, str]:
        if self._driver is not None:
            return self._driver.availability(self._config.base_url)
        try:
            from . import browser
        except ImportError as err:          # pragma: no cover -- packaging fault
            return False, f"browser support is missing: {err}"
        return browser.availability(self._config.base_url)

    _LEDGER_LABEL = "site"

    # -- the client interface ----------------------------------------------

    #: `hosters.HosterRoute` passes the original file-host link with a job, so
    #: an expiring download URL (1fichier: five minutes) is renewed at fetch time.
    TAKES_SOURCE = True

    def add(self, url: str, *, save_path: str | None = None, name: str = "",
            source: str = "") -> bool:
        """Record a job. The bytes are fetched by the next `completed` sweep.

        Refusals that can be decided without touching the network are decided
        here, so an operator finds out at grab time rather than discovering a
        queue row that quietly never moves.
        """
        self._told.why = ""
        if not self.configured:
            return False
        if not str(url or "").lower().startswith(("http://", "https://")):
            log.warning("site downloader was handed a %s link, not an HTTP one",
                        str(url).split(":", 1)[0] or "blank")
            return False
        return self._append_job(url, {
            "url": url,
            "source": str(source or ""),
            "name": name,
            "save_path": save_path or self._config.save_path,
            "state": "pending",
            "detail": "",
            "file": "",
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

    def _run(self, row: dict) -> None:
        """Fetch one job, in place, recording why if it did not work."""
        url = row.get("url", "")
        if row.get("source"):
            # Unlocked at grab time, but this job may have waited longer than
            # the host's download URL lives; ask the account again now.
            from .hosters import fresh_link
            url = fresh_link(row["source"]) or url
        host = SitePolicy._host(url)
        if host in self._forbidden:
            row.update(state="failed",
                       detail="this site answered 403 earlier in this session")
            return
        allowed, why = self._policy.allowed(url)
        if not allowed:
            row.update(state="failed", detail=why)
            log.warning("refusing %s: %s", host, why)
            return
        target = Path(row.get("save_path") or self._config.save_path)
        try:
            if self.protocol == "browser":
                saved = self._browser_fetch(url, target)
            else:
                saved = self._direct_fetch(url, target)
        except Exception as err:
            row.update(state="failed", detail=f"{type(err).__name__}: {err}")
            log.warning("site download failed: %s", err)
            return
        row.update(state="done", detail="", file=str(saved))

    @staticmethod
    def _is_archive_org_host(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        return host == "archive.org" or host.endswith(".archive.org")

    @staticmethod
    def _archive_org_session():
        try:
            from . import hub
            from .ia_session import get_session
            return get_session(hub.HOME)
        except Exception:
            return None

    def _get_with_archive_auth(self, url: str, base_headers: dict[str, str],
                               ia_cookie: str):
        """Follow redirects while attaching Archive.org cookies ONLY to archive.org hosts."""
        current = url
        for _ in range(8):
            hdrs = dict(base_headers)
            if ia_cookie and self._is_archive_org_host(current):
                hdrs["Cookie"] = ia_cookie
            resp = self._session.get(
                current, stream=True, timeout=self._config.timeout,
                headers=hdrs, allow_redirects=False,
            )
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                nxt = urljoin(current, resp.headers["Location"])
                resp.close()
                current = nxt
                continue
            return resp
        return self._session.get(
            current, stream=True, timeout=self._config.timeout,
            headers=base_headers,
        )

    def _direct_fetch(self, url: str, target: Path) -> Path:
        """A plain GET, streamed to disk, with the manners turned on.

        Retries only what a server asked to have retried -- 429 and 503 carry
        Retry-After and mean "later". Everything else that is not a 200 is
        reported as it stands; in particular a 403 stops this host for the
        rest of the session rather than being tried again with a different
        hat on. For archive.org / *.archive.org URLs, attaches the saved
        Archive.org login cookie (never sent to other hosts) and explains a
        401 clearly when no Archive.org login is configured.
        """
        target.mkdir(parents=True, exist_ok=True)
        is_ia = self._is_archive_org_host(url)
        ia_sess = self._archive_org_session() if is_ia else None
        ia_cookie = (ia_sess.header() or "") if ia_sess is not None else ""
        renewed_ia = False
        attempts = 3
        for attempt in range(attempts):
            self._policy.wait(url)
            base_headers = {"User-Agent": self._config.user_agent}
            if is_ia and ia_cookie:
                response = self._get_with_archive_auth(url, base_headers, ia_cookie)
            else:
                response = self._session.get(
                    url, stream=True, timeout=self._config.timeout,
                    headers=base_headers)
            status = response.status_code
            if status == 401 and is_ia:
                response.close()
                if ia_sess is not None and ia_cookie and not renewed_ia:
                    renewed_ia = True
                    ia_sess.renew_after_failure()
                    ia_cookie = ia_sess.header() or ""
                    if ia_cookie:
                        continue
                if ia_cookie:
                    raise RuntimeError(
                        "Archive.org returned 401 Unauthorized; check or re-save "
                        "your Archive.org login (ROM Hub -> Archive.org card)")
                raise RuntimeError(
                    "this item needs an Archive.org login (ROM Hub -> Archive.org card)")
            if status == SITE_FORBIDDEN:
                response.close()
                self._forbidden.add(SitePolicy._host(url))
                raise RuntimeError(
                    "the site answered 403; ROMarr does not retry a refusal "
                    "or disguise the request to get round one")
            if status in SITE_RETRY and attempt < attempts - 1:
                after = response.headers.get("Retry-After", "")
                response.close()
                self._policy._sleep(_retry_after(after, self._config.delay))
                continue
            response.raise_for_status()
            return _stream_to(response, target, url)
        raise RuntimeError("the site asked us to come back later, three times")

    def _browser_fetch(self, url: str, target: Path) -> Path:
        # The same clock the plain GET waits on. A browser loading a page is a
        # request to the same small server, and honouring a crawl-delay in one
        # mode and ignoring it in the other would be absurd.
        self._policy.wait(url)
        driver = self._driver
        if driver is None:
            from . import browser as driver          # noqa: N813
        return driver.fetch(
            url, target,
            endpoint=self._config.base_url,
            ua_token=self._config.user_agent,
            timeout=self._config.timeout,
            remote_dir=self._config.remote_download_dir,
            path_mappings=self.path_mappings,
            # Checked again where it lands. `allowed` above cleared the page;
            # a click routinely crosses to a file host with its own robots.txt.
            allowed=self._policy.allowed,
        )


def _retry_after(header: str, fallback: float) -> float:
    """Seconds to wait, from a Retry-After that may be either legal form.

    Capped: a server is allowed to say "an hour", and a download client that
    then sleeps for an hour inside an import sweep looks exactly like a
    download client that has hung.
    """
    try:
        return min(float(header), 300.0)
    except (TypeError, ValueError):
        pass
    try:
        when = parsedate_to_datetime(header)
    except (TypeError, ValueError):
        return fallback
    if when is None:
        return fallback
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, min((when - datetime.now(timezone.utc)).total_seconds(), 300.0))


def _filename_for(response, url: str) -> str:
    """The name to save under: what the server said, else what the URL says.

    Content-Disposition first because that is the site telling us the file's
    real name, and the real name carries the region and revision a DAT check
    and the importer both read. Any directory component is dropped -- a
    filename arriving from someone else's server is not allowed to choose a
    path.
    """
    disposition = response.headers.get("Content-Disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition)
    name = ""
    if match:
        name = unquote(match.group(1).strip())
    if not name:
        name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = os.path.basename(name.replace("\\", "/")).strip()
    return name or "download.bin"


def _stream_to(response, target: Path, url: str) -> Path:
    """Write the body to `target`, via a .partial so a half file never imports."""
    destination = target / _filename_for(response, url)
    partial = destination.with_suffix(destination.suffix + ".partial")
    with response:
        with open(partial, "wb") as fh:
            for chunk in response.iter_content(chunk_size=1 << 20):
                if chunk:
                    fh.write(chunk)
    partial.replace(destination)
    return destination


@dataclass
class HubConfig:
    """Configuration for the ROM Hub download lane."""
    save_path: str
    base_url: str = ""          # carried for the status row like every client
    #: How many plugin fetches to run per sweep. One, for the same reason the
    #: site lane runs one: a plugin fetch is a subprocess talking to a network
    #: the operator allowlisted, not a firehose.
    max_active: int = 1


class HubDownloader(_LedgerClient):
    """ROM Hub plugins as a download client.

    The lane that makes an enabled plugin part of acquisition instead of a
    CLI curiosity: search results from the hub protocol carry a `hub://`
    URL, `add` records the job in a ledger beside the downloads, and the
    sweep asks the plugin for its gated FetchPlan and streams the files
    through the Hub's own downloader. From here on the file is like any
    other finished download: the import sweep matches it to its queue row
    by name and runs it through DAT verification and naming.

    The Hub's `import` verb uploads straight to the library server, which
    is exactly the pipeline this lane must NOT take -- ROMarr owns import.
    So this fetches only, into staging, and lets the normal path do the rest.
    """

    #: Jobs are labelled with the release title for the same reason the site
    #: lane labels them: the import sweep matches a finished download to its
    #: queue row by that title.
    TAKES_NAME = True

    LEDGER = ".romarr-hub.json"

    protocol = "hub"

    def __init__(self, config: HubConfig, fetch=None):
        self._config = config
        #: Injectable for tests; live use goes through hub.fetch, which owns
        #: the PluginProcess lifecycle and the sandbox policy.
        self._fetch = fetch
        self.detail = ""
        self.path_mappings: list | tuple = ()

    @property
    def name(self) -> str:
        return "ROM Hub"

    @property
    def configured(self) -> bool:
        return bool(self._config.save_path)

    def reachable(self) -> bool:
        from . import hub
        if not self.configured:
            self.detail = "no download directory set"
            return False
        if not hub.available():
            self.detail = "ROM Hub is not installed in this container"
            return False
        plugins = hub.searchable_plugins()
        if not plugins:
            self.detail = ("ROM Hub is installed but no enabled plugin "
                           "declares search")
            return False
        try:
            Path(self._config.save_path).mkdir(parents=True, exist_ok=True)
        except OSError as err:
            self.detail = f"download directory is not writable: {err.strerror}"
            return False
        self.detail = f"{len(plugins)} searchable plugin(s): " \
                      + ", ".join(plugins)
        return True

    _LEDGER_LABEL = "hub"

    def add(self, url: str, *, save_path: str | None = None,
            name: str = "") -> bool:
        """Record a hub job. The plugin fetch happens in the next sweep."""
        self._told.why = ""
        if not self.configured:
            return False
        if not str(url or "").startswith("hub://"):
            log.warning("hub downloader was handed a %s link, not a hub:// one",
                        str(url).split(":", 1)[0] or "blank")
            return False
        from . import hub
        try:
            hub.decode_result(url)
        except ValueError as err:
            log.warning("refusing an undecodable hub release: %s", err)
            return False
        return self._append_job(url, {
            "url": url,
            "name": name,
            "save_path": save_path or self._config.save_path,
            "state": "pending",
            "detail": "",
            "file": "",
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

    def _run(self, row: dict) -> None:
        """Fetch one hub job through its plugin, recording why if it failed."""
        from . import hub
        try:
            result = hub.decode_result(row.get("url", ""))
        except ValueError as err:
            row.update(state="failed", detail=str(err))
            return
        target = Path(row.get("save_path") or self._config.save_path)
        try:
            if self._fetch is not None:
                outcome = self._fetch(result, target)
            else:
                outcome = hub.fetch(result, target)
        except Exception as err:  # pragma: no cover -- hub.fetch catches
            outcome = {"ok": False, "error": f"{type(err).__name__}: {err}",
                       "files": []}
        if not outcome.get("ok") or not outcome.get("files"):
            row.update(state="failed",
                       detail=str(outcome.get("error") or "no files fetched"))
            return
        # A multi-file plan (a disc set) is reported by its directory, which
        # is what the import sweep already understands from qBittorrent; a
        # single file is reported by the file itself.
        files = outcome["files"]
        row.update(state="done", detail="",
                   file=str(Path(files[0]) if len(files) == 1
                            else Path(files[0]).parent))


def hand_off(client, url: str, *, name: str = "") -> bool:
    """Give a client a release, telling the ones that can use it its title.

    The importer matches a finished download to its queue row by the release
    title, so a client that can label a job with it produces imports and one
    that cannot produces downloads nobody claims. Only some can, and handing
    the keyword to the rest is a TypeError -- hence the declaration on the
    class rather than a signature check here.
    """
    if name and getattr(client, "TAKES_NAME", False):
        return client.add(url, name=name)
    return client.add(url)


def hand_off_with_id(client, url: str, *, name: str = "") -> tuple[bool, str]:
    """`hand_off`, plus the client's own id for the job when it reports one.

    Clients that cannot report an id return an empty string, and the importer
    then matches by infohash or by title. qBittorrent returns its job tag.
    """
    ok = hand_off(client, url, name=name)
    return ok, (getattr(client, "last_job_id", "") or "") if ok else ""


def torrent_queue_hash(download_id: str, release_id: str) -> str:
    """Prefer the recorded client job ID, falling back to a legacy magnet hash."""
    if download_id:
        identity = download_id.lower()
        return identity if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", identity) else ""
    if release_id.startswith("btih:"):
        from .retained_collection import magnet_hash

        return magnet_hash(f"magnet:?xt=urn:{release_id}")
    return ""


def active_torrent_queue_hash(item, client_id: str) -> str:
    """Return the active queue item's concrete hash on this configured client."""
    if isinstance(item, dict):
        owner, state = item.get("download_client"), item.get("state")
        download_id, release_id = item.get("download_id"), item.get("release_id")
    else:
        owner, state = item.download_client, item.state
        download_id, release_id = item.download_id, item.release_id
    if not client_id or owner != client_id or state in ("imported", "failed"):
        return ""
    return torrent_queue_hash(download_id or "", release_id or "")


def match_queue_item(queue, download: dict, *,
                     client_id: str = "", client_protocol: str = ""):
    """The queue row a finished download belongs to, or None.

    Prefer the recorded infohash, client job id, or qBittorrent tag. Legacy
    rows without a comparable identity can still match an exact release
    title, but file size never establishes identity.
    """
    reporting_client = download.get("_romarr_client")
    reporting_id = str(
        client_id
        or getattr(reporting_client, "romarr_id", "")
        or getattr(reporting_client, "config_id", "")
        or download.get("_romarr_client_id")
        or ""
    ).strip()
    reporting_protocol = str(
        client_protocol
        or getattr(reporting_client, "protocol", "")
        or ""
    ).strip().lower()
    if download.get("_romarr_exact_torrent_owner"):
        found = str(download.get("hash") or "").lower()
        exact = [item for item in queue if found and active_torrent_queue_hash(item, reporting_id) == found]
        return exact[0] if len(exact) == 1 else None

    def client_matches(item) -> bool:
        """Return True when `item` is compatible with the reporting client and protocol."""
        if getattr(item, "collection_ownership_superseded", False):
            return False
        release_id = str(getattr(item, "release_id", "") or "")
        download_id = str(getattr(item, "download_id", "") or "")
        download_client = str(getattr(item, "download_client", "") or "").strip()
        if download_client and reporting_id and download_client != reporting_id:
            return False
        if ((_torrent_tag(download_id) or release_id.startswith("btih:"))
                and reporting_protocol and reporting_protocol != "torrent"):
            return False
        return True

    tags = {part.strip() for part in str(download.get("tags") or "").split(",")
            if part.strip()}
    tag_matches = [item for item in queue
                   if _torrent_tag(getattr(item, "download_id", ""))
                   and _torrent_tag(item.download_id) in tags
                   and client_matches(item)]
    if tag_matches:
        exact_tags = [item for item in tag_matches
                      if reporting_id and str(getattr(item, "download_client", "") or "").strip() == reporting_id]
        chosen_tags = exact_tags or tag_matches
        return chosen_tags[0] if len(chosen_tags) == 1 else None

    found = str(download.get("hash") or "").strip().lower()
    job = str(download.get("id") or "").strip()
    if found or job:
        compatible = [item for item in queue if client_matches(item)]
        exact = [item for item in compatible
                 if reporting_id and str(getattr(item, "download_client", "") or "").strip() == reporting_id]
        legacy = [item for item in compatible
                  if not (reporting_id and str(getattr(item, "download_client", "") or "").strip() == reporting_id)]
        # The job id first: several games picked out of one collection torrent
        # share its hash, and only the job id tells them apart.
        for pool in (exact, legacy):
            for item in pool:
                if job and item.download_id == job:
                    return item
        for pool in (exact, legacy):
            for item in pool:
                if found and item.release_id == f"btih:{found}":
                    return item

    def identity_conflicts(item):
        """Return True when the reporting client or recorded job identity conflicts with `item`."""
        release_id = str(getattr(item, "release_id", "") or "")
        download_id = str(getattr(item, "download_id", "") or "")
        download_client = str(getattr(item, "download_client", "") or "").strip()
        if download_client and reporting_id and download_client != reporting_id:
            return True
        if ((_torrent_tag(download_id) or release_id.startswith("btih:"))
                and reporting_protocol and reporting_protocol != "torrent"):
            return True
        if _torrent_tag(download_id):
            return bool(tags)  # A matching tag would already have matched.
        if found and release_id.startswith("btih:"):
            return True  # An equal hash would already have matched above.
        return bool(job and download_id)

    name = download.get("name", "")
    title_candidates = [item for item in queue
                        if item.release == name and not identity_conflicts(item)]
    grabbed_matches = [item for item in title_candidates if item.state == "grabbed"]
    if grabbed_matches:
        return grabbed_matches[0] if len(grabbed_matches) == 1 else None
    review_matches = [item for item in title_candidates
                      if item.state in ("import-review", "import-failed")]
    return review_matches[0] if len(review_matches) == 1 else None


def accepts_unverified_torrent(client) -> bool:
    """A paste can carry private tracker metadata even without a private flag."""
    from .clients import QBittorrent

    if isinstance(client, TorBox):
        # This is a stored, operator-controlled opt-in, not a claim in the
        # request or in the unverified magnet/URL.
        return client.allows_private_torrents
    # Only client adapters for operator-managed torrent clients. Opaque
    # adapters, including ones that can delegate to another service, do not
    # become trusted simply because no cloud adapter was recognized.
    return isinstance(client, (
        QBittorrent, Transmission, Deluge, Rtorrent, SynologyDownloadStation,
        UTorrent, Aria2, Flood, FreeboxDownload, Hadouken, Porla, Blackhole,
    ))


def pick_client(protocol: str, clients: list) -> object | None:
    """The first configured, reachable client that speaks this protocol.

    Configured is checked before reachable so an unconfigured client is simply
    skipped rather than producing a connection error on every request.
    """
    wanted = (protocol or "torrent").lower()
    if wanted == "hoster":
        from .hosters import HosterRoute

        return HosterRoute.for_clients(clients)
    for client in clients:
        if getattr(client, "protocol", "") != wanted:
            continue
        if not getattr(client, "configured", True):
            continue
        return client
    return None


# --- configuration schema --------------------------------------------------
#
# The *arr applications describe each client type as a field list and render
# the add/edit form from it, so the UI never hard-codes a client's fields and a
# new client type needs no UI change. Same here.
#
# `secret` fields are write-only: they are accepted from the form and stored,
# but replaced with a placeholder on the way out so a password cannot be read
# back out of the API by anyone who can reach it.

FIELD = lambda name, label, kind="text", default="", **kw: {  # noqa: E731
    "name": name, "label": label, "type": kind, "default": default, **kw
}

_COMMON = [
    FIELD("name", "Name"),
    FIELD("enable", "Enable", "bool", True),
    FIELD("host", "Host", default="localhost"),
    FIELD("port", "Port", "int"),
    FIELD("use_ssl", "Use SSL", "bool", False),
    FIELD("url_base", "URL Base", help="Adds a prefix, for use behind a reverse proxy"),
]

# Per-client remote-to-local path translation for setups where multiple
# external clients (e.g. qBittorrent and SABnzbd in separate containers)
# download to different folders or report the same container path (/downloads).
_PATH_MAPPING_FIELDS = [
    FIELD("remote_path", "Remote Path (optional)",
          help="Path prefix this download client reports (e.g. /downloads or "
               "/data/torrents). Set with Local Path when this client sees a "
               "different folder than ROMarr, or when multiple clients report "
               "the same container path."),
    FIELD("local_path", "Local Path (optional)",
          help="Matching path as ROMarr sees it (e.g. /downloads/qbt or "
               "/downloads/sab). Takes priority over global Remote path "
               "mappings for downloads from this client."),
]


def _debrid_fields(token_help: str, save_default: str,
                   token_label: str = "API Token") -> list:
    """The form every debrid row has: a credential and somewhere to put files.

    Written once because the differences between these services are in their
    APIs, not in what an operator types. Seven hand-copied field lists would
    drift, and the one that drifted would be the one whose Save Path silently
    stopped being asked for.
    """
    return [
        FIELD("name", "Name"),
        FIELD("enable", "Enable", "bool", True),
        FIELD("api_token", token_label, "secret", help=token_help),
        FIELD("save_path", "Save Path", default=save_default,
              help="The service fetches the release on its own hardware; "
                   "ROMarr downloads the result into here and imports from "
                   "it. Only what ROMarr itself sent is ever touched."),
    ]

def _mdm_fields(default_name: str, save_default: str, *,
                category_default: str = "romarr",
                extra: list | None = None) -> list:
    """Shared form schema for Mister Download Manager companion clients."""
    fields = [
        FIELD("name", "Name", default=default_name),
        FIELD("enable", "Enable", "bool", True),
        FIELD("mode", "Mode", "select", "cli",
              options=[("cli", "Local MDM CLI (Standalone)"),
                       ("remote", "Remote MDM Daemon / Desktop (HTTPS)")],
              help="Local CLI runs misterdownloadmanager-cli directly; "
                   "Remote talks to `misterdownloadmanager --headless` or Desktop."),
        FIELD("save_path", "Save Path", default=save_default,
              help="Where finished files land; the importer reads here."),
        FIELD("cli_path", "MDM CLI Binary (optional)",
              help="Blank uses the managed MDM binary or misterdownloadmanager-cli on PATH."),
        FIELD("remote_url", "Remote MDM URL",
              help="Only for Remote mode, e.g. https://127.0.0.1:8463"),
        FIELD("api_token", "Remote API Token", "secret",
              help="Bearer token shown by MDM Remote Access (Remote mode only)."),
        FIELD("verify_tls", "Verify TLS Certificate", "bool", False,
              help="Leave unchecked for MDM's self-signed HTTPS certificate."),
        FIELD("category", "Category", default=category_default,
              help="Optional MDM category in Remote mode (programs, compressed, other)."),
    ]
    if extra:
        fields.extend(extra)
    return fields


CLIENT_TYPES = {
    "qbittorrent": {
        "label": "qBittorrent",
        "protocol": "torrent",
        "default_port": 8080,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("api_key", "API Key", "secret", clearable=True,
                  help="qBittorrent 5.2+ (Tools > Options > WebUI). Used "
                       "instead of the username and password when set; "
                       "empty the field to remove a saved key."),
            FIELD("category", "Category", default="romarr"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "transmission": {
        "label": "Transmission",
        "protocol": "torrent",
        "default_port": 9091,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Label", default="romarr"),
            FIELD("save_path", "Download directory"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "deluge": {
        "label": "Deluge",
        "protocol": "torrent",
        "default_port": 8112,
        "fields": _COMMON + [
            FIELD("password", "WebUI Password", "secret",
                  help="The WebUI password, not the daemon's. Default: deluge"),
            FIELD("category", "Label", default="romarr",
                  help="Needs the Label plugin; ignored when it is not enabled"),
            FIELD("save_path", "Download directory"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "rtorrent": {
        "label": "rTorrent",
        "protocol": "torrent",
        "default_port": 8080,
        "fields": _COMMON + [
            FIELD("username", "Username",
                  help="Basic auth on the web server in front of rTorrent, "
                       "if any. Digest-only proxies are not supported."),
            FIELD("password", "Password", "secret"),
            FIELD("rpc_path", "RPC Path", default="/RPC2"),
            FIELD("category", "Label", default="romarr"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "synology": {
        "label": "Synology Download Station",
        "protocol": "torrent",
        "default_port": 5000,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "vuze": {
        "label": "Vuze",
        "protocol": "torrent",
        "default_port": 9091,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Label", default="romarr",
                  help="Needs Vuze's Transmission RPC plugin, which is not "
                       "installed by default. Vuze itself is no longer "
                       "developed -- BiglyBT is the fork that is."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "biglybt": {
        "label": "BiglyBT",
        "protocol": "torrent",
        "default_port": 9091,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Label", default="romarr",
                  help="Needs BiglyBT's Transmission RPC plugin, which is "
                       "not installed by default."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "utorrent": {
        "label": "uTorrent / BitTorrent",
        "protocol": "torrent",
        "default_port": 8080,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Label", default="romarr",
                  help="The Web UI cannot label a torrent added by URL, so "
                       "the label is applied afterwards using the magnet's "
                       "own infohash. A release grabbed as a .torrent link "
                       "has no hash to use and lands unlabelled."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "aria2": {
        "label": "Aria2",
        "protocol": "torrent",
        "default_port": 6800,
        "fields": _COMMON + [
            FIELD("secret", "RPC Secret", "secret",
                  help="aria2c --rpc-secret. Sent as the first argument of "
                       "every call, which is the only place aria2 looks."),
            FIELD("save_path", "Download Directory",
                  help="Passed as aria2's `dir`. Leave blank to use the "
                       "daemon's own default."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "flood": {
        "label": "Flood",
        "protocol": "torrent",
        "default_port": 3000,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Tag", default="romarr",
                  help="Flood has tags rather than categories; this is one"),
            FIELD("save_path", "Destination",
                  help="Where Flood tells its client to put the download. "
                       "Blank uses the client's default."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "freebox": {
        "label": "Freebox Download",
        "protocol": "torrent",
        "default_port": 443,
        "fields": _COMMON + [
            FIELD("api_url", "API URL", default="/api/v1/",
                  help="The API base and version, as the box serves it"),
            FIELD("app_id", "App ID", default="romarr"),
            FIELD("app_token", "App Token", "secret",
                  help="Issued once, after somebody authorises the app on "
                       "the front panel of the box. ROMarr cannot do that "
                       "part."),
            FIELD("save_path", "Destination Directory",
                  help="A path as the Freebox sees it, e.g. /Disque dur/roms"),
            FIELD("category", "Subfolder", default="romarr",
                  help="The box has no labels, so a category is a subfolder "
                       "of the destination"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "hadouken": {
        "label": "Hadouken",
        "protocol": "torrent",
        "default_port": 7070,
        "fields": _COMMON + [
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Label", default="romarr"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "porla": {
        "label": "porla",
        "protocol": "torrent",
        "default_port": 1337,
        "fields": _COMMON + [
            FIELD("api_token", "API Token", "secret",
                  help="A porla JWT, from `porla auth token` or the web UI"),
            FIELD("save_path", "Save Path",
                  help="Blank uses porla's own default or the preset's"),
            FIELD("category", "Category", default="romarr"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "realdebrid": {
        "label": "Real-Debrid",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From real-debrid.com/apitoken. Magnets only -- Real-Debrid "
            "takes .torrent files as an upload, which indexers do not offer.",
            "/downloads/realdebrid"),
    },
    "alldebrid": {
        "label": "AllDebrid",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From alldebrid.com/apikeys. Magnets and infohashes only.",
            "/downloads/alldebrid", token_label="API Key"),
    },
    "premiumize": {
        "label": "Premiumize",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From premiumize.me/account. Takes magnets and .torrent URLs.",
            "/downloads/premiumize", token_label="API Key"),
    },
    "torbox": {
        "label": "TorBox",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From torbox.app/settings. Accepts magnets and torrent files fetched through Prowlarr.",
            "/downloads/torbox", token_label="API Key") + [
            FIELD("cached_only", "Cached torrents only", "bool", False,
                  help="Ask TorBox to reject torrents that are not already cached."),
            FIELD("seed_mode", "Seeding", "select", "",
                  options=[("", "TorBox account default"), ("auto", "Automatic"),
                           ("seed", "Seed"), ("never", "Do not seed")],
                  help="Optional override of the TorBox account's seeding setting."),
            FIELD("allow_private", "Allow private tracker torrents", "bool", False,
                  help="Send private tracker metadata to TorBox only if your tracker permits it."),
        ],
    },
    "debridlink": {
        "label": "Debrid-Link",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From debrid-link.com/webapp/apikey. Takes magnets and "
            ".torrent URLs.",
            "/downloads/debridlink"),
    },
    "offcloud": {
        "label": "Offcloud",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "From offcloud.com account settings. Cloud downloads need the "
            "cloud add-on on the account; without it every add is refused.",
            "/downloads/offcloud", token_label="API Key"),
    },
    "putio": {
        "label": "put.io",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _debrid_fields(
            "An OAuth token from put.io/account/api/apps. Takes magnets and "
            ".torrent URLs.",
            "/downloads/putio", token_label="OAuth Token"),
    },
    "linksnappy": {
        "label": "Linksnappy",
        "protocol": "torrent",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name"),
            FIELD("enable", "Enable", "bool", True),
            # The one debrid service with no API key: it authenticates with
            # the account itself and answers with a session cookie.
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("save_path", "Save Path", default="/downloads/linksnappy",
                  help="Magnets only. Linksnappy adds a torrent stopped, so "
                       "ROMarr starts it into the account's root folder "
                       "before it will download anything."),
        ],
    },
    "sabnzbd": {
        "label": "SABnzbd",
        "protocol": "usenet",
        "default_port": 8080,
        "fields": _COMMON + [
            FIELD("api_key", "API Key", "secret"),
            FIELD("category", "Category", default="romarr"),
            FIELD("remove_completed", "Remove Completed", "bool", False,
                  help="After a fully successful import, delete the download's "
                       "own folder and take the job out of SABnzbd's history. "
                       "ROMarr needs write access to the download folder."),
        ] + _PATH_MAPPING_FIELDS,
    },
    "nzbget": {
        "label": "NZBGet",
        "protocol": "usenet",
        "default_port": 6789,
        "fields": _COMMON + [
            FIELD("username", "Username", default="nzbget"),
            FIELD("password", "Password", "secret"),
            FIELD("category", "Category", default="romarr"),
        ] + _PATH_MAPPING_FIELDS,
    },
    "nzbvortex": {
        "label": "NZBVortex",
        "protocol": "usenet",
        "default_port": 4321,
        "fields": _COMMON + [
            FIELD("api_key", "API Key", "secret",
                  help="NZBVortex → Preferences → API. It is never sent: it "
                       "is hashed with a nonce from each side."),
            FIELD("category", "Group", default="",
                  help="NZBVortex calls categories groups. The group must "
                       "already exist."),
            FIELD("verify_tls", "Verify TLS Certificate", "bool", False,
                  help="NZBVortex serves HTTPS with a certificate it made "
                       "for itself, so this is off by default. Turn it on if "
                       "you have put a real certificate in front of it."),
        ] + _PATH_MAPPING_FIELDS,
    },
    # The two blackholes. No API, no connection, no driver: a folder ROMarr
    # writes into and a folder it reads out of. They are how somebody uses a
    # client this module does not speak -- including one that does not exist
    # yet.
    "torrentblackhole": {
        "label": "Torrent Blackhole",
        "protocol": "torrent",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name", default="Torrent Blackhole"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("drop_path", "Torrent Folder",
                  default="/downloads/blackhole/torrents",
                  help="Where the .torrent is written. Point your client's "
                       "watch directory at this."),
            FIELD("watch_path", "Watch Folder",
                  default="/downloads/blackhole/complete",
                  help="Where your client leaves what it finished. The "
                       "importer reads here."),
            FIELD("magnet_extension", "Magnet File Extension",
                  default=".magnet",
                  help="A magnet has no file to write, so it is written as "
                       "one line of text. Clients that cannot read these "
                       "need a .torrent link from the indexer instead."),
            FIELD("settle", "Settle Seconds", "int", 60,
                  help="How long a finished item must sit untouched before "
                       "it is imported. Nothing announces the end of a "
                       "write, and importing a growing file produces a "
                       "truncated ROM."),
        ],
    },
    "usenetblackhole": {
        "label": "Usenet Blackhole",
        "protocol": "usenet",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name", default="Usenet Blackhole"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("drop_path", "NZB Folder",
                  default="/downloads/blackhole/nzb",
                  help="Where the .nzb is written. Point your client's watch "
                       "directory at this."),
            FIELD("watch_path", "Watch Folder",
                  default="/downloads/blackhole/complete",
                  help="Where your client leaves what it finished. The "
                       "importer reads here."),
            FIELD("settle", "Settle Seconds", "int", 60,
                  help="How long a finished item must sit untouched before "
                       "it is imported."),
        ],
    },
    # The two ROM-site modes. They are separate types rather than one type
    # with a dropdown because they route differently: a plugin declares which
    # of the two its site needs, `pick_client` reads that off the release, and
    # a single row that could be either would make the routing depend on
    # something nobody configured.
    "direct": {
        "label": "Direct HTTP",
        "protocol": "direct",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name", default="Direct HTTP"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("save_path", "Save Path", default="/downloads/sites",
                  help="Where fetched files land; the importer reads here"),
            FIELD("delay", "Seconds between requests", "int", 5,
                  help="A site's own robots.txt crawl-delay wins when it "
                       "asks for longer"),
            FIELD("max_active", "Files per sweep", "int", 1,
                  help="How many queued downloads to fetch per sweep"),
        ],
    },
    "hub": {
        "label": "ROM Hub",
        "protocol": "hub",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name", default="ROM Hub"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("save_path", "Save Path", default="/downloads/hub",
                  help="Where plugin fetches land; the importer reads here"),
            FIELD("max_active", "Files per sweep", "int", 1,
                  help="How many queued plugin downloads to fetch per sweep"),
        ],
    },
    "browser": {
        "label": "Headless Browser",
        "protocol": "browser",
        "default_port": 0,
        "fields": [
            FIELD("name", "Name", default="Headless Browser"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("save_path", "Save Path", default="/downloads/sites"),
            FIELD("host", "Browser Host",
                  help="Blank launches Chromium here. For a browser in "
                       "another container, run `playwright run-server "
                       "--host 0.0.0.0 --port 3000` on it and set Scheme to "
                       "ws -- the driver runs there and streams the finished "
                       "file back, so the two need no shared directory."),
            FIELD("port", "Browser Port", "int", 3000),
            FIELD("scheme", "Scheme", default="ws",
                  help="ws for a playwright run-server; http for a bare "
                       "`chromium --remote-debugging-port`, which can only "
                       "hand the file over through a shared directory."),
            FIELD("remote_download_dir", "Browser's Download Directory",
                  help="Only for an http endpoint, and only when both "
                       "containers can see the same directory. Translated "
                       "with the remote path mappings."),
            FIELD("delay", "Seconds between requests", "int", 5),
            FIELD("max_active", "Files per sweep", "int", 1,
                  help="How many queued browser downloads to fetch per sweep"),
        ],
    },
    "mdm_torrent": {
        "label": "Standalone BitTorrent (MDM)",
        "protocol": "torrent",
        "default_port": 0,
        "fields": _mdm_fields("Standalone BitTorrent (MDM)", "/downloads/torrents"),
    },
    "mdm_http": {
        "label": "Standalone Direct HTTP (MDM)",
        "protocol": "direct",
        "default_port": 0,
        "fields": _mdm_fields(
            "Standalone Direct HTTP (MDM)", "/downloads/sites", category_default="",
            extra=[FIELD("connections", "Connections", "int", 8,
                         help="Parallel HTTP range connections (1 to 128).")],
        ),
    },
    "builtin_nzb": {
        "label": "Standalone Usenet (NNTP)",
        "protocol": "usenet",
        "default_port": 563,
        "fields": [
            FIELD("name", "Name", default="Standalone Usenet (NNTP)"),
            FIELD("enable", "Enable", "bool", True),
            FIELD("host", "NNTP Host", default="",
                  help="Usenet news server hostname (e.g. news.example.com)."),
            FIELD("port", "NNTP Port", "int", 563),
            FIELD("use_ssl", "Use SSL / TLS", "bool", True),
            FIELD("verify_tls", "Verify TLS Certificate", "bool", True,
                  help="Required for TLS connections. For a private certificate authority, set the trusted CA file."),
            FIELD("tls_ca_file", "Trusted TLS CA File", default="",
                  help="Optional PEM CA certificate path on the ROMarr server; the server hostname must match its certificate."),
            FIELD("username", "Username"),
            FIELD("password", "Password", "secret"),
            FIELD("connections", "Connections", "int", 8,
                  help="Concurrent NNTP connections (1 to 32)."),
            FIELD("save_path", "Save Path", default="/downloads/usenet",
                  help="Where decoded Usenet downloads land; the importer reads here."),
            FIELD("category", "Category", default="romarr"),
        ],
    },
}

SECRET_PLACEHOLDER = "********"


def base_url_for(cfg: dict) -> str:
    """Assemble host/port/ssl/url_base into the URL a client actually uses.

    Stored as parts rather than one string because that is what the form
    edits, and joining them in one place keeps a stray trailing slash or a
    missing scheme from becoming three different bugs.
    """
    scheme = "https" if cfg.get("use_ssl") else "http"
    host = str(cfg.get("host") or "localhost").strip().rstrip("/")
    # Tolerate someone pasting a whole URL into the host field.
    for prefix in ("https://", "http://"):
        if host.startswith(prefix):
            host = host[len(prefix):]
            scheme = prefix[:-3]
    port = cfg.get("port")
    base = f"{scheme}://{host}" + (f":{int(port)}" if port else "")
    url_base = str(cfg.get("url_base") or "").strip().strip("/")
    return f"{base}/{url_base}" if url_base else base


def build_client(cfg: dict, *, data_dir: str = ""):
    """Turn a stored configuration into a live client, or None if unknown."""
    kind = str(cfg.get("type") or "").lower()
    spec = CLIENT_TYPES.get(kind)
    if spec is None:
        return None
    builder = _MODULE_BUILDERS.get(kind)
    if builder is not None:
        # Clients kept in their own dl_*.py module build and stamp themselves.
        return builder(cfg, data_dir=data_dir)
    url = base_url_for(cfg)
    category = cfg.get("category") or "romarr"

    if kind == "qbittorrent":
        from .clients import QBittorrent, QbitConfig
        client = QBittorrent(QbitConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category,
            api_key=cfg.get("api_key", "")))
    elif kind == "transmission":
        client = Transmission(TransmissionConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category,
            save_path=cfg.get("save_path", "")))
    elif kind == "deluge":
        client = Deluge(DelugeConfig(
            base_url=url, password=cfg.get("password", ""), category=category,
            save_path=cfg.get("save_path", "")))
    elif kind == "rtorrent":
        # Credentials ride in the URL because that is where XML-RPC over
        # basic auth expects them.
        rpc = "/" + str(cfg.get("rpc_path") or "/RPC2").strip("/")
        endpoint = url
        if cfg.get("username"):
            from urllib.parse import quote, urlsplit, urlunsplit
            parts = urlsplit(url)
            netloc = (f"{quote(cfg['username'], safe='')}:"
                      f"{quote(cfg.get('password', ''), safe='')}@{parts.netloc}")
            endpoint = urlunsplit((parts.scheme, netloc, parts.path,
                                   parts.query, parts.fragment))
        client = Rtorrent(RtorrentConfig(
            base_url=endpoint.rstrip("/") + rpc, category=category))
    elif kind == "synology":
        client = SynologyDownloadStation(SynologyConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", "")))
    elif kind in ("vuze", "biglybt"):
        # Both are the Transmission RPC behind a plugin, so they are built
        # with Transmission's own configuration rather than a copy of it.
        client = (Vuze if kind == "vuze" else BiglyBT)(TransmissionConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category))
    elif kind == "utorrent":
        client = UTorrent(UTorrentConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category))
    elif kind == "aria2":
        client = Aria2(Aria2Config(
            base_url=url, secret=cfg.get("secret", ""),
            save_path=cfg.get("save_path", "")))
    elif kind == "flood":
        client = Flood(FloodConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category,
            save_path=cfg.get("save_path", "")))
    elif kind == "freebox":
        # The API base and version are part of the address, not a path the
        # client appends, because the box serves them together and an
        # operator who has moved them needs to be able to say so.
        api = "/" + str(cfg.get("api_url") or "/api/v1/").strip("/")
        client = FreeboxDownload(FreeboxConfig(
            base_url=url.rstrip("/") + api,
            app_id=cfg.get("app_id", ""), app_token=cfg.get("app_token", ""),
            save_path=cfg.get("save_path", ""),
            category=cfg.get("category", "")))
    elif kind == "hadouken":
        client = Hadouken(HadoukenConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category))
    elif kind == "porla":
        client = Porla(PorlaConfig(
            base_url=url, api_token=cfg.get("api_token", ""),
            save_path=cfg.get("save_path", ""), category=category))
    elif kind == "torbox":
        client = TorBox(TorBoxConfig(
            api_token=cfg.get("api_token", ""),
            save_path=cfg.get("save_path", ""),
            cached_only=cfg.get("cached_only") is True,
            seed_mode=str(cfg.get("seed_mode") or ""),
            allow_private=cfg.get("allow_private") is True))
    elif kind in DEBRID_CLIENTS:
        # Every debrid service takes the same configuration and differs only
        # in the class that reads it, so they are built from a table rather
        # than from eight indistinguishable branches.
        debrid = DEBRID_CLIENTS[kind]
        client = debrid(DebridConfig(
            api_token=cfg.get("api_token", ""),
            save_path=cfg.get("save_path", ""),
            base_url=debrid.DEFAULT_URL,
            username=cfg.get("username", ""),
            password=cfg.get("password", "")))
    elif kind in ("torrentblackhole", "usenetblackhole"):
        client = Blackhole(BlackholeConfig(
            drop_path=cfg.get("drop_path", ""),
            watch_path=cfg.get("watch_path", ""),
            mode="usenet" if kind == "usenetblackhole" else "torrent",
            magnet_extension=str(cfg.get("magnet_extension") or ".magnet"),
            settle=float(cfg.get("settle") if cfg.get("settle") is not None
                         else 60)))
    elif kind == "nzbvortex":
        client = NZBVortex(NzbVortexConfig(
            base_url=url, api_key=cfg.get("api_key", ""),
            category=cfg.get("category", ""),
            verify_tls=bool(cfg.get("verify_tls", False))))
    elif kind == "sabnzbd":
        client = SABnzbd(SabConfig(
            base_url=url, api_key=cfg.get("api_key", ""), category=category,
            remove_completed=_checkbox(cfg.get("remove_completed"), False)))
    elif kind == "nzbget":
        client = NZBGet(NzbgetConfig(
            base_url=url, username=cfg.get("username", ""),
            password=cfg.get("password", ""), category=category))
    elif kind == "hub":
        client = HubDownloader(HubConfig(
            save_path=cfg.get("save_path", ""),
            max_active=max(1, int(cfg.get("max_active") or 1))))
    elif kind in ("direct", "browser"):
        # A blank host means "launch one here", so an unset host must not be
        # assembled into `ws://localhost:3000` -- that would point the driver
        # at a machine nobody configured and fail as a connection refused
        # rather than as the local launch that was asked for.
        endpoint = ""
        if kind == "browser" and cfg.get("host"):
            # base_url_for only speaks http and https; the scheme decides how
            # the finished file gets back here, so it is a field of its own
            # rather than a guess from the port number.
            scheme = str(cfg.get("scheme") or "ws").strip().lower()
            endpoint = re.sub(r"^https?://", f"{scheme}://", url, count=1)
        client = SiteDownloader(SiteConfig(
            save_path=cfg.get("save_path", ""),
            mode=kind,
            base_url=endpoint,
            remote_download_dir=cfg.get("remote_download_dir", ""),
            delay=float(cfg.get("delay") or SITE_DELAY),
            max_active=max(1, int(cfg.get("max_active") or 1))))
    elif kind == "mdm_torrent":
        client = MdmTorrentClient(MdmTorrentConfig(
            mode=str(cfg.get("mode") or "cli"),
            save_path=cfg.get("save_path", ""),
            cli_path=cfg.get("cli_path", ""),
            remote_url=cfg.get("remote_url", ""),
            api_token=cfg.get("api_token", ""),
            verify_tls=bool(cfg.get("verify_tls", False)),
            category=cfg.get("category", "romarr"),
            data_dir=data_dir,
        ))
    elif kind == "mdm_http":
        raw_conns = cfg.get("connections")
        conns = int(raw_conns) if raw_conns not in (None, "") else 8
        client = MdmDirectClient(MdmDirectConfig(
            mode=str(cfg.get("mode") or "cli"),
            save_path=cfg.get("save_path", ""),
            connections=conns,
            cli_path=cfg.get("cli_path", ""),
            remote_url=cfg.get("remote_url", ""),
            api_token=cfg.get("api_token", ""),
            verify_tls=bool(cfg.get("verify_tls", False)),
            category=cfg.get("category", ""),
            data_dir=data_dir,
        ))
    elif kind == "builtin_nzb":
        raw_port = cfg.get("port")
        raw_conns = cfg.get("connections")
        use_ssl = bool(cfg.get("use_ssl", True))
        client = BuiltinNzbClient(BuiltinNzbConfig(
            host=cfg.get("host", ""),
            port=int(raw_port) if raw_port not in (None, "") else (563 if use_ssl else 119),
            use_ssl=use_ssl,
            verify_tls=bool(cfg.get("verify_tls", True)),
            tls_ca_file=cfg.get("tls_ca_file", ""),
            username=cfg.get("username", ""),
            password=cfg.get("password", ""),
            connections=int(raw_conns) if raw_conns not in (None, "") else 8,
            save_path=cfg.get("save_path", ""),
            category=cfg.get("category", "romarr"),
        ))
    else:
        return None

    # Carry the stored identity so callers can report which row failed.
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or spec["label"]
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client


def _all_client_specs() -> dict:
    """Return every known client schema (including gated ones) for secret redaction/merging."""
    specs = dict(_CORE_CLIENT_TYPES)
    specs.update(_KNOWN_MODULE_SPECS)
    specs.update(CLIENT_TYPES)
    return specs


def redact(cfg: dict) -> dict:
    """A client configuration safe to send to a browser."""
    secrets = {f["name"] for spec in _all_client_specs().values()
               for f in spec.get("fields", []) if f["type"] == "secret"}
    return {
        k: (SECRET_PLACEHOLDER if k in secrets and v else v)
        for k, v in cfg.items()
    }


def merge_secrets(new: dict, old: dict | None) -> dict:
    """Keep the stored secret when the form sends back the placeholder.

    An edit form shows `********` for a password. Saving that verbatim would
    silently replace the real credential with eight asterisks -- the client
    would then fail to authenticate and nothing would say why.
    """
    if not old:
        return new
    spec = _all_client_specs().get(str(new.get("type") or "").lower(), {})
    for field in spec.get("fields", []):
        if field["type"] != "secret":
            continue
        name = field["name"]
        # A clearable secret takes an emptied field as "remove it"; only the
        # placeholder or an omitted key keeps what is stored.
        if field.get("clearable") and new.get(name) == "":
            continue
        if new.get(name) in (SECRET_PLACEHOLDER, "", None):
            new[name] = old.get(name, "")
    return new


def _stamp_client(client, cfg: dict, label: str):
    """Apply the standard build_client identity and path mapping to a client."""
    client.config_id = cfg.get("id")
    client.display_name = cfg.get("name") or label
    client.enabled = bool(cfg.get("enable", True))
    remote_path = str(cfg.get("remote_path") or "").strip()
    local_path = str(cfg.get("local_path") or "").strip()
    if remote_path and local_path:
        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
    return client


def _torrent_rows_active(rows: list[dict], state_fn) -> list[dict]:
    """Shape normalized torrent rows for the stall check."""
    return [{"hash": row["hash"], "id": row["hash"], "name": row["name"],
             "progress": row["fraction"], "dlspeed": row["speed"],
             "num_seeds": row["seeds"], "state": state_fn(row)}
            for row in rows]


def _torrent_rows_progress(rows: list[dict], state_fn) -> dict[str, dict]:
    """Shape normalized torrent rows for the queue page."""
    return {row["hash"]: {"progress": round(row["fraction"] * 100, 1),
                          "eta": row["eta"], "speed": row["speed"],
                          "dl_state": state_fn(row)}
            for row in rows}


def _remote_join(directory: str, leaf: str) -> str:
    """Join a folder on a download client's host with one more component.

    The folder belongs to the machine the client runs on, which need not be
    the one ROMarr runs on, so neither os.path nor pathlib can be asked which
    separator it uses. A path written with backslashes and no forward slashes
    is a Windows one; anything else is joined with "/".
    """
    raw = str(directory or "")
    separator = "\\" if ("\\" in raw and "/" not in raw) else "/"
    base = raw.rstrip("/\\")
    if not base:
        return (raw[:1] + leaf) if raw else leaf
    return base + separator + leaf


def _remote_absolute(path: str) -> bool:
    """Absolute on either OS: /x, \\x or C:\\x."""
    return path.startswith(("/", "\\")) or bool(re.match(r"^[A-Za-z]:[\\/]", path))


def _remote_path_ok(path) -> bool:
    """An absolute path with no `..` and no NUL, on either OS.

    A client's reported folder is handed to the importer as a place to read
    from. A relative or climbing path there is a bug or a lie, and either way
    not somewhere to go looking.
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    if ".." in path.replace("\\", "/").split("/"):
        return False
    return _remote_absolute(path)


def _checkbox(value, default: bool) -> bool:
    """A stored checkbox, whether it was saved as a bool or as text."""
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _count(value) -> int:
    """A non-negative int from whatever a client sent (-1 means unknown)."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(number, 0)


_SERVICE_LINK = re.compile(r"(?:https?|ftp)://\S+", re.I)


def _service_text(text) -> str:
    """Text from a client made safe to show: links cut, length bounded.

    A hoster link can carry a session or premium token, so none is shown or
    logged.
    """
    return _SERVICE_LINK.sub("<link>", str(text or "")).strip()[:200]


# --------------------------------------------------- clients in own modules --
#
# Modular download client adapters live in `dl_<kind>.py` (shipped in the
# `rom-hub-downloaders` ROM Hub plugin, with optional in-tree fallback on
# non-App-Store builds). `refresh_client_modules()` registers any installed
# plugin adapters dynamically so installing `rom-hub-downloaders` unlocks
# all modular clients without a restart.
_MODULE_BUILDERS: dict = {}
_CORE_CLIENT_TYPES: dict = dict(CLIENT_TYPES)
_KNOWN_MODULE_SPECS: dict = {}


def refresh_client_modules(*, env=None) -> list[str]:
    """Load/reload download client adapters according to plugin policy and remove stale ones."""
    from . import downloader_plugins

    allowed_core = downloader_plugins.allowed_core_client_kinds(env=env)
    # Restore or gate core client specs depending on App Store / plugin-only policy.
    for _kind, _spec in _CORE_CLIENT_TYPES.items():
        if allowed_core is None or _kind in allowed_core:
            CLIENT_TYPES[_kind] = _spec
        else:
            CLIENT_TYPES.pop(_kind, None)

    loaded_kinds: list[str] = []
    next_builders: dict = {}
    next_specs: dict = {}
    for _module in downloader_plugins.load_client_modules(env=env):
        for _kind, _spec in _module.CLIENT_TYPES.items():
            _KNOWN_MODULE_SPECS[_kind] = _spec
            if _kind in _CORE_CLIENT_TYPES and _kind not in _MODULE_BUILDERS:
                raise RuntimeError(f"download client kind {_kind!r} is defined twice")
            if allowed_core is not None and _kind not in allowed_core:
                continue
            next_specs[_kind] = _spec
            next_builders[_kind] = _module.build
            loaded_kinds.append(_kind)
    for stale_kind in list(_MODULE_BUILDERS.keys()):
        if stale_kind not in next_builders:
            CLIENT_TYPES.pop(stale_kind, None)
            _MODULE_BUILDERS.pop(stale_kind, None)
    for _kind, _spec in next_specs.items():
        CLIENT_TYPES[_kind] = _spec
        _MODULE_BUILDERS[_kind] = next_builders[_kind]
    return loaded_kinds


refresh_client_modules()
