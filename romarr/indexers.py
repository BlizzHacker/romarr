"""Prowlarr search, the way the *arrs do it.

Prowlarr aggregates every configured torrent and usenet indexer behind one
Torznab-ish API, which is why ROMarr talks to it rather than to indexers
directly: adding a new tracker becomes a Prowlarr concern, not a ROMarr one.

Two things here are load-bearing and easy to get wrong:

  * Prowlarr's `downloadUrl`/`magnetUrl` are links back to Prowlarr itself with
    the API key in the query string. Handing one to a user, a log, or a public
    page leaks the key. Only a literal `magnet:` URI is safe to pass around; for
    anything else the grab has to go through Prowlarr server-side.
  * Category filtering must happen in the query, not after. Asking an indexer
    for "Mario" unfiltered returns films, and a scoring pass that has to reject
    them is doing work the indexer would have done for free.
"""

from __future__ import annotations

import html
import logging
import math
import time
from email.utils import parsedate_to_datetime
import re
from dataclasses import dataclass
from threading import Lock
from urllib.parse import (
    parse_qsl, unquote_plus, urlencode, urljoin, urlsplit, urlunsplit,
)

import requests

from .release_guards import is_nzb_link, published_iso
from .selection import CONSOLE_CATEGORIES, PC_GAME_CATEGORIES, Release

log = logging.getLogger(__name__)

# Newznab category ids sent with every search. Console + PC games only.
SEARCH_CATEGORIES = (1000, 4050)
# Asked for separately, never folded into SEARCH_CATEGORIES: general trackers
# file ROMs under Other (8000) and PC games under plain PC (4000, with 4020),
# and in one combined query those categories' films, albums and apps would
# use up each indexer's result limit before the games did.
OTHER_SEARCH_CATEGORIES = (8000, 4000)

# A .torrent metainfo file is small compared with the ROMs it describes. Keep
# the local proxy bounded so a broken or hostile indexer cannot fill RAM.
MAX_TORRENT_BYTES = 32 * 1024 * 1024
MAX_BENCODE_TOKENS = 500_000
MAX_BENCODE_DEPTH = 64


class IndexerBackoff(requests.RequestException):
    """A shared indexer asked this client to pause further requests."""

    def __init__(self, retry_after: int, *, asked: bool = True, sent: bool = True):
        """Expose a safe retry delay without retaining credential-bearing URLs."""
        self.retry_after = retry_after
        #: Whether the indexer's own Retry-After set the wait, not ROMarr's fallback.
        self.asked = asked
        #: Whether the request reached the indexer; False when the cooldown held it back.
        self.sent = sent
        super().__init__(f"indexer rate limited; retry in {retry_after} seconds")


def indexer_timeout(cfg: dict) -> int:
    """Validate a saved or unsaved indexer's request timeout in seconds."""
    value = cfg.get("timeout", 60)
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError("indexer timeout must be an integer from 1 to 300 seconds")
    value = int(value)
    if not 1 <= value <= 300:
        raise ValueError("indexer timeout must be an integer from 1 to 300 seconds")
    return value


class _IndexerRequests:
    """Non-blocking HTTP 429 cooldown shared by one client's concurrent calls."""

    def __init__(self):
        """Keep deadlines monotonic and state updates atomic."""
        self._lock = Lock()
        self._until = 0.0
        self._failures = 0
        self._generation = 0

    @staticmethod
    def _asked_delay(response) -> float | None:
        """The response's own Retry-After in seconds, or None when it has no usable one."""
        header = str((getattr(response, "headers", {}) or {}).get("Retry-After", ""))
        if len(header) <= 128:
            try:
                delay = (int(header) if re.fullmatch(r"[0-9]+", header)
                         else parsedate_to_datetime(header).timestamp() - time.time())
                if math.isfinite(delay) and delay > 0:
                    # Respect a server's longer explicit pause, bounded to a day.
                    return min(float(delay), 86400.0)
            except (ValueError, TypeError, OverflowError, AttributeError):
                pass
        return None

    @classmethod
    def _delay(cls, response, failures: int) -> float:
        """Read Retry-After without trusting unbounded or malformed headers."""
        asked = cls._asked_delay(response)
        if asked is not None:
            return asked
        return float(min(30 * (2 ** min(failures - 1, 5)), 900))

    def get(self, session, url: str, **kwargs):
        """Fail fast during cooldown; never sleep or expose a keyed URL."""
        with self._lock:
            remaining = self._until - time.monotonic()
            if remaining > 0:
                raise IndexerBackoff(max(1, math.ceil(remaining)), sent=False)
            generation = self._generation
        response = session.get(url, **kwargs)
        if getattr(response, "status_code", None) == 429:
            with self._lock:
                self._failures += 1
                self._generation += 1
                delay = self._delay(response, self._failures)
                self._until = max(self._until, time.monotonic() + delay)
                remaining = max(1, math.ceil(self._until - time.monotonic()))
            asked = self._asked_delay(response) is not None
            _close_response(response)
            raise IndexerBackoff(remaining, asked=asked)
        with self._lock:
            # An older successful request cannot undo a newer rate-limit signal.
            if generation == self._generation and getattr(response, "ok", False):
                self._failures = 0
        return response


class IndexerRefused(requests.RequestException):
    """An indexer answered a search with a Newznab error document.

    Newznab reports a used up API limit (500), a download limit (501) or a
    bad key (100-199) this way, often with HTTP 200, and an empty-looking
    answer is not an empty search. ``retry_after`` is the response's
    Retry-After in seconds, or None.
    """

    def __init__(self, code: int, retry_after: float | None = None):
        """Keep the Newznab code and Retry-After, never the request URL."""
        self.code = code
        self.retry_after = retry_after
        super().__init__(f"the indexer refused the search (newznab error {code})")


def _raise_for_newznab_error(response) -> None:
    """Raise IndexerRefused when a search body is a Newznab ``<error>`` document."""
    import xml.etree.ElementTree as ET

    from .downloaders import retry_after_seconds

    try:
        root = ET.fromstring(response.text)
    except ET.ParseError:
        return
    if root.tag.rsplit("}", 1)[-1].lower() != "error":
        return
    try:
        code = int(root.get("code") or 0)
    except ValueError:
        code = 0
    raise IndexerRefused(code, retry_after_seconds(response))


class ProwlarrDownloadError(ValueError):
    """A Prowlarr torrent could not be fetched safely.

    ``status`` is the HTTP error Prowlarr answered with, when that was the
    reason, and ``retry_after`` its Retry-After in seconds: Prowlarr passes
    on an indexer's refusal, and answers 429 itself while it has the indexer
    disabled.
    """

    def __init__(self, message: str, *, status: int | None = None,
                 retry_after: float | None = None):
        """Keep the reason, and the HTTP answer when there was one."""
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _close_response(response) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _read_bencoded_string(data: bytes, pos: int) -> tuple[bytes, int]:
    colon = data.find(b":", pos)
    if colon < 0:
        raise ValueError("missing string length")
    length_text = data[pos:colon]
    if (not length_text or not length_text.isdigit()
            or (len(length_text) > 1 and length_text.startswith(b"0"))):
        raise ValueError("invalid string length")
    length = int(length_text)
    end = colon + 1 + length
    if end > len(data):
        raise ValueError("string runs past end")
    return data[colon + 1:end], end


def _skip_bencoded(data: bytes, pos: int, *, depth: int,
                   budget: list[int]) -> int:
    """Validate and skip one bencode value without building a ROM-sized tree."""
    if depth > MAX_BENCODE_DEPTH:
        raise ValueError("bencode nesting is too deep")
    budget[0] -= 1
    if budget[0] < 0 or pos >= len(data):
        raise ValueError("bencode is too large or incomplete")
    marker = data[pos]
    if 48 <= marker <= 57:
        _, end = _read_bencoded_string(data, pos)
        return end
    if marker == ord("i"):
        end = data.find(b"e", pos + 1)
        if end < 0:
            raise ValueError("unterminated integer")
        value = data[pos + 1:end]
        digits = value[1:] if value.startswith(b"-") else value
        if (not digits or not digits.isdigit()
                or value.startswith(b"+")
                or (len(digits) > 1 and digits.startswith(b"0"))
                or value == b"-0"):
            raise ValueError("invalid integer")
        return end + 1
    if marker in (ord("l"), ord("d")):
        is_dict = marker == ord("d")
        pos += 1
        while pos < len(data) and data[pos] != ord("e"):
            if is_dict:
                budget[0] -= 1
                if budget[0] < 0:
                    raise ValueError("bencode has too many values")
                _, pos = _read_bencoded_string(data, pos)
                if pos >= len(data) or data[pos] == ord("e"):
                    raise ValueError("dictionary has no value")
            pos = _skip_bencoded(data, pos, depth=depth + 1,
                                 budget=budget)
        if pos >= len(data):
            raise ValueError("unterminated collection")
        return pos + 1
    raise ValueError("invalid bencode marker")


def _is_torrent_payload(data: bytes) -> bool:
    """Require a complete bencoded dictionary with a dictionary-valued info."""
    if not isinstance(data, bytes) or len(data) < 8 or data[:1] != b"d":
        return False
    pos = 1
    found_info = False
    budget = [MAX_BENCODE_TOKENS]
    try:
        while pos < len(data) and data[pos] != ord("e"):
            budget[0] -= 1
            if budget[0] < 0:
                return False
            key, pos = _read_bencoded_string(data, pos)
            if key == b"info":
                if pos >= len(data) or data[pos] != ord("d"):
                    return False
                found_info = True
            pos = _skip_bencoded(data, pos, depth=1, budget=budget)
        return found_info and pos == len(data) - 1 and data[pos:] == b"e"
    except (ValueError, OverflowError):
        return False


def torrent_is_private(data: bytes) -> bool | None:
    """Read the metainfo's private flag, or None for invalid or ambiguous input."""
    if not isinstance(data, bytes) or len(data) > MAX_TORRENT_BYTES or not _is_torrent_payload(data):
        return None
    pos = 1
    private = None
    budget = [MAX_BENCODE_TOKENS]
    while pos < len(data) - 1:
        key, pos = _read_bencoded_string(data, pos)
        if key != b"info":
            pos = _skip_bencoded(data, pos, depth=1, budget=budget)
            continue
        if private is not None:
            return None
        private = False
        pos += 1  # The validated info value is a dictionary.
        while data[pos] != ord("e"):
            key, pos = _read_bencoded_string(data, pos)
            end = _skip_bencoded(data, pos, depth=2, budget=budget)
            if key == b"private" and data[pos:end] != b"i0e":
                private = True
            pos = end
        pos += 1
    return private


# Trackers merged into a rebuilt magnet. An infoHash alone is enough only if
# the client finds peers by DHT; indexers hand back bare hashes routinely, and
# a magnet with no announce target can simply never start.
_DEFAULT_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.tracker.cl:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://exodus.desync.com:6969/announce",
)


def _download_link(row: dict, *, private: bool = False) -> str:
    """The safest usable link for a Prowlarr result.

    Prowlarr's field names mislead. `magnetUrl` is frequently NOT a magnet: for
    several indexers it is a link back to Prowlarr carrying `?apikey=<key>` in
    the query string, while the real magnet sits in `guid`. Accepting `guid`
    only when it looked like an http URL therefore discarded a perfectly good
    magnet and reported the release as having no download link -- which is how
    every Pirate Bay and KickassTorrents result failed.

    Order is by safety first and then by what actually works:

      * A literal magnet carries no credential and needs no proxy.
      * `downloadUrl` is Prowlarr fetching the .torrent on our behalf. It
        embeds Prowlarr's API key, so it is fit to hand to a download client
        server-side and never to a browser or a log -- sanitise_for_display
        enforces that at the boundary.
      * A magnet rebuilt from `infoHash` comes last of the usable options,
        because it announces to the public trackers below and nothing else.
      * `guid` as an http URL is the final fallback. It is an identifier, not a
        download -- frequently a details page -- so it must never outrank a
        real `downloadUrl` or a rebuilt magnet.

    `private` suppresses the rebuild entirely. A private tracker's torrent
    disables DHT and PEX and announces only to the tracker itself carrying the
    account's passkey, so a magnet rebuilt with public announce URLs can never
    find a peer. Preferring that rebuild over Prowlarr's own download URL --
    which is what happened whenever a private result carried an infohash --
    turned a working grab into a torrent that sat at zero peers forever, after
    the release had been selected correctly. Returning nothing here instead is
    the honest outcome: it surfaces in History as "no usable download link"
    rather than as a download that never starts.
    """
    def http(*fields: str) -> str:
        for field in fields:
            value = str(row.get(field) or "")
            if value.lower().startswith(("http://", "https://")):
                return value
        return ""

    for field in ("magnetUrl", "guid"):
        value = str(row.get(field) or "")
        if value.startswith("magnet:"):
            return value

    if private:
        # No rebuild is possible, so any link that routes through Prowlarr will
        # do -- it holds the passkey and fetches the .torrent server-side.
        return http("downloadUrl", "magnetUrl", "guid")

    # A real download link beats a rebuilt magnet: it resolves to the actual
    # torrent, with the announce URLs the release was published with, rather
    # than to a hash plus four guesses.
    download_url = http("downloadUrl")
    if download_url:
        return download_url

    info_hash = str(row.get("infoHash") or "").strip()
    if info_hash:
        from urllib.parse import quote
        magnet = f"magnet:?xt=urn:btih:{info_hash}"
        title = str(row.get("title") or "")
        if title:
            magnet += f"&dn={quote(title)}"
        return magnet + "".join(f"&tr={quote(t)}" for t in _DEFAULT_TRACKERS)

    return http("magnetUrl", "guid")


def parse_prowlarr_indexer_ids(raw) -> tuple[int, ...]:
    """Parse optional Prowlarr indexer IDs from a CSV string or sequence of ints."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,\s]+", raw.strip()) if t.strip()]
    elif isinstance(raw, (list, tuple, set)):
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    else:
        raise ValueError("indexer_ids must be a comma-separated string or list of positive integers")
    ids: list[int] = []
    for tok in tokens:
        if not re.fullmatch(r"\d+", tok):
            raise ValueError(f"invalid Prowlarr indexer ID: {tok!r}")
        val = int(tok)
        if val <= 0:
            raise ValueError(f"Prowlarr indexer ID must be positive: {val}")
        if val not in ids:
            ids.append(val)
    return tuple(ids)


def parse_prowlarr_search_other(raw) -> bool:
    """Parse Prowlarr's optional search_other flag (defaults to True when omitted)."""
    if raw is None or raw == "":
        return True
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    raise ValueError("search_other must be a boolean")


@dataclass(frozen=True)
class ProwlarrConfig:
    base_url: str
    api_key: str
    timeout: int = 60
    indexer_ids: tuple[int, ...] = ()
    search_other: bool = True


class Prowlarr:
    """Minimal Prowlarr client: search, and grab server-side."""

    #: The IndexerStatus (romarr.indexer_status) whose backed-off indexers a
    #: search leaves out, set by ROMarr. None asks every configured indexer.
    indexer_status = None

    #: Seconds the list of Prowlarr's indexers is reused while one is left out
    #: of a search limited to configured indexer ids (names rarely change).
    CATALOG_TTL = 300
    #: The same for a search of all of Prowlarr's indexers, which the list
    #: replaces while one is left out: short, so an indexer added or enabled
    #: in Prowlarr is searched within seconds.
    CATALOG_TTL_ALL = 10
    #: Seconds before a failed read of that list is tried again.
    CATALOG_RETRY = 60

    def __init__(self, config: ProwlarrConfig, session: requests.Session | None = None):
        """Initialize Prowlarr client with optional shared HTTP session."""
        self._config = config
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._requests = _IndexerRequests()
        self._privacy: dict[int, bool] | None = None
        self._privacy_lock = Lock()
        # Shared, not copied, by the per-search copies ROMarr makes.
        self._catalog: dict = {"at": None, "rows": None}
        self._catalog_lock = Lock()
        #: Indexers the last search on this copy left out, name -> seconds of
        #: backoff left. ROMarr reports these, not every indexer backing off.
        self.left_out: dict[str, float] = {}

    def _url(self, path: str, **params) -> str:
        base = self._config.base_url.rstrip("/")
        query = urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        return f"{base}/api/v1/{path.lstrip('/')}" + (f"?{query}" if query else "")

    def _private_ids(self) -> dict[int, bool]:
        """Which of Prowlarr's indexers are private trackers, by id.

        Search results do not say. `privacy` is a property of the indexer, and
        two decisions downstream need it per result -- whether a zero seeder
        count is fatal, and whether a magnet may be rebuilt from an infohash.

        Successful lookups are cached for the life of the client. A failure
        treats results as public for this search and leaves the cache cold
        so the next search can retry.
        """
        with self._privacy_lock:
            if self._privacy is not None:
                return self._privacy
            privacy: dict[int, bool] = {}
            try:
                url = f"{self._config.base_url.rstrip('/')}/api/v1/indexer"
                response = self._requests.get(self._session,
                    url, headers={"X-Api-Key": self._config.api_key},
                    timeout=self._config.timeout)
                response.raise_for_status()
                for row in response.json():
                    if isinstance(row, dict) and row.get("id") is not None:
                        privacy[int(row["id"])] = str(row.get("privacy", "")).lower() == "private"
            except (requests.RequestException, ValueError) as err:
                log.warning("could not read indexer privacy from prowlarr: %s",
                            err.__class__.__name__)
                return {}
            self._privacy = privacy
            return privacy

    def search(self, term: str, *, limit: int = 100) -> list[Release]:
        """Search every configured indexer for a game.

        Two queries: the game categories, then Other on its own. The second
        is best-effort -- a failure there never costs the game results -- and
        what it finds is only kept by the scorer when the title proves it is
        a ROM (selection.other_has_rom_evidence).
        """
        self.left_out = {}
        if not self._config.base_url:
            return []
        # One after the other, deliberately. Run concurrently (tried in #259)
        # the two fan-outs queue behind each other inside Prowlarr, which
        # limits requests per indexer: the Other query then hit the 60s
        # timeout and its results were lost, for little time saved (82s
        # against 93s on a 54-indexer install). In sequence each takes ~30s.
        rows = self._search_rows(term, SEARCH_CATEGORIES, limit)
        other: list[dict] = []
        if self._config.search_other:
            try:
                other = self._search_rows(term, OTHER_SEARCH_CATEGORIES, limit)
            except Exception as err:  # noqa: BLE001 - best effort; never costs the game results
                log.warning("prowlarr Other-category search failed: %s", err.__class__.__name__)
                other = []
        seen = {str(r.get("guid") or r.get("downloadUrl") or r.get("title")) for r in rows}
        rows += [r for r in other
                 if str(r.get("guid") or r.get("downloadUrl") or r.get("title")) not in seen]
        privacy = self._private_ids()
        return [self._to_release(row, privacy) for row in rows]

    def _indexer_catalog(self, max_age: float | None = None) -> list[tuple[int, str, bool]] | None:
        """Prowlarr's indexers as (id, name, enabled), or None when it cannot say.

        A list older than ``max_age`` seconds (CATALOG_TTL by default) is read
        again; a failed read is not retried for CATALOG_RETRY seconds.
        """
        with self._catalog_lock:
            at = self._catalog["at"]
            age = None if at is None else time.monotonic() - at
            if age is not None and self._catalog["rows"] is None and age < self.CATALOG_TTL:
                return None
            if age is not None and age < (self.CATALOG_TTL if max_age is None else max_age):
                return self._catalog["rows"]
            try:
                response = self._requests.get(
                    self._session, f"{self._config.base_url.rstrip('/')}/api/v1/indexer",
                    headers={"X-Api-Key": self._config.api_key},
                    timeout=self._config.timeout)
                response.raise_for_status()
                rows = [(int(row["id"]), str(row.get("name") or ""), bool(row.get("enable", True)))
                        for row in response.json()
                        if isinstance(row, dict) and row.get("id") is not None]
            except (requests.RequestException, ValueError, TypeError) as err:
                log.warning("could not list prowlarr's indexers: %s", err.__class__.__name__)
                # Not asked again for a minute: every search would otherwise
                # wait on it again, one behind another.
                self._catalog.update(at=time.monotonic() - self.CATALOG_TTL + self.CATALOG_RETRY,
                                     rows=None)
                return None
            self._catalog.update(at=time.monotonic(), rows=rows)
            return rows

    def _search_indexer_ids(self) -> list[int] | None:
        """The indexerIds to search: None for all, [] when every one is backing off.

        An indexer backing off (romarr.indexer_status) is left out, as Sonarr
        leaves a blocked indexer out of its searches. Prowlarr does not know:
        it redirects usenet downloads, so it never sees the indexer refuse a
        grab. With nothing backing off, or no list of indexers to work from,
        the search is the one it always was.
        """
        configured = list(self._config.indexer_ids) or None
        status = self.indexer_status
        blocked = status.blocked() if status is not None else {}
        if not blocked:
            return configured
        # With no ids configured the list stands in for Prowlarr's own "all",
        # so it must be current: a stale one would miss a new indexer.
        catalog = self._indexer_catalog(None if configured is not None else self.CATALOG_TTL_ALL)
        if catalog is None:
            return configured
        waits = {status.key(name): waiting for name, waiting in blocked.items()}
        names = {indexer_id: name for indexer_id, name, _ in catalog}
        candidates = (configured if configured is not None
                      else [indexer_id for indexer_id, _, enabled in catalog if enabled])
        allowed = [indexer_id for indexer_id in candidates
                   if status.key(names.get(indexer_id, "")) not in waits]
        if len(allowed) == len(candidates):
            return configured
        # Both of a search's queries add to what it left out (search resets it).
        self.left_out = {**self.left_out,
                         **{names[indexer_id]: waits[status.key(names[indexer_id])]
                            for indexer_id in candidates if indexer_id not in allowed}}
        return allowed

    def _search_rows(self, term: str, categories, limit: int) -> list[dict]:
        indexer_ids = self._search_indexer_ids()
        if indexer_ids == []:
            return []
        url = self._url("search", query=term, categories=list(categories),
                        indexerIds=indexer_ids, type="search", limit=limit)
        response = self._requests.get(self._session,
            url, headers={"X-Api-Key": self._config.api_key},
            timeout=self._config.timeout,
        )
        response.raise_for_status()
        body = response.json()
        return body if isinstance(body, list) else []

    def is_prowlarr_download_url(self, url: str) -> bool:
        """Whether a result URL points back to this configured Prowlarr host.

        Only URLs on this explicitly configured origin are eligible for local
        fetching. A result cannot make ROMarr request an arbitrary LAN target.
        """
        try:
            target = urlsplit(str(url))
            base = urlsplit(self._config.base_url)
            if (target.username is not None or target.password is not None
                    or base.username is not None or base.password is not None
                    or target.scheme.lower() not in ("http", "https")
                    or base.scheme.lower() not in ("http", "https")
                    or not target.hostname or not base.hostname):
                return False
            target_port = target.port or (443 if target.scheme.lower() == "https" else 80)
            base_port = base.port or (443 if base.scheme.lower() == "https" else 80)
            return (target.scheme.lower() == base.scheme.lower()
                    and target.hostname.lower() == base.hostname.lower()
                    and target_port == base_port)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _without_api_key(url: str) -> str:
        parts = urlsplit(url)
        query = [(key, value) for key, value in
                 parse_qsl(parts.query, keep_blank_values=True)
                 if key.lower() != "apikey"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode(query, doseq=True), ""))

    @classmethod
    def _terminal_magnet(cls, url: str) -> str | None:
        """Return a clean, identifiable magnet URI, or None for other values."""
        if len(url) > 8192:
            return None
        try:
            parts = urlsplit(url)
            if (parts.scheme.lower() != "magnet" or parts.netloc
                    or parts.path):
                return None
            topics = [value for key, value in
                      parse_qsl(parts.query, keep_blank_values=True)
                      if key.lower() == "xt"]
        except ValueError:
            return None
        for topic in topics:
            lowered = topic.lower()
            if lowered.startswith("urn:btih:"):
                digest = topic[len("urn:btih:"):]
                if re.fullmatch(r"(?:[a-f0-9]{40}|[a-z2-7]{32})",
                                digest.lower()):
                    return cls._without_api_key_from_magnet(url)
            elif lowered.startswith("urn:btmh:1220"):
                digest = topic[len("urn:btmh:1220"):]
                if re.fullmatch(r"[a-f0-9]{64}", digest.lower()):
                    return cls._without_api_key_from_magnet(url)
        return None

    @staticmethod
    def _without_api_key_from_magnet(url: str) -> str:
        """Remove credentials while retaining the magnet's original encoding."""
        parts = urlsplit(url)
        query = "&".join(
            field for field in parts.query.split("&")
            if unquote_plus(field.partition("=")[0]).lower() != "apikey")
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))

    def fetch_torrent(self, download_url: str) -> bytes | str:
        """Fetch a Prowlarr torrent or magnet without exposing its URL to remote clients.

        Redirects stay on the configured Prowlarr origin. In particular, a
        redirect cannot send the API key to an indexer or another host.
        """
        if not self.is_prowlarr_download_url(download_url):
            raise ProwlarrDownloadError(
                "Prowlarr returned a download outside its configured host")
        current = download_url
        for _ in range(6):
            if not self.is_prowlarr_download_url(current):
                raise ProwlarrDownloadError(
                    "Prowlarr redirected the download outside its configured host")
            try:
                response = self._session.get(
                    self._without_api_key(current),
                    headers={"X-Api-Key": self._config.api_key},
                    timeout=self._config.timeout, stream=True,
                    allow_redirects=False)
            except requests.RequestException as err:
                raise ProwlarrDownloadError(
                    "could not fetch the torrent from Prowlarr") from err
            if response.status_code in (301, 302, 303, 307, 308):
                location = (getattr(response, "headers", {}) or {}).get("Location", "")
                if not location:
                    _close_response(response)
                    raise ProwlarrDownloadError(
                        "Prowlarr redirected the download without a location")
                magnet = self._terminal_magnet(location)
                _close_response(response)
                if magnet is not None:
                    return magnet
                current = urljoin(current, location)
                continue
            if not response.ok:
                from .downloaders import retry_after_seconds

                _close_response(response)
                raise ProwlarrDownloadError(
                    f"Prowlarr torrent request failed with HTTP {response.status_code}",
                    status=response.status_code, retry_after=retry_after_seconds(response))
            length = (getattr(response, "headers", {}) or {}).get("Content-Length")
            if length:
                try:
                    declared_size = int(length)
                except (TypeError, ValueError):
                    _close_response(response)
                    raise ProwlarrDownloadError(
                        "Prowlarr returned an invalid torrent size")
                if declared_size < 0:
                    _close_response(response)
                    raise ProwlarrDownloadError(
                        "Prowlarr returned an invalid torrent size")
                if declared_size > MAX_TORRENT_BYTES:
                    _close_response(response)
                    raise ProwlarrDownloadError(
                        "Prowlarr torrent exceeds the 32 MiB safety limit")
            chunks = []
            total = 0
            try:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_TORRENT_BYTES:
                        raise ProwlarrDownloadError(
                            "Prowlarr torrent exceeds the 32 MiB safety limit")
                    chunks.append(chunk)
            except ProwlarrDownloadError:
                _close_response(response)
                raise
            except Exception as err:
                _close_response(response)
                raise ProwlarrDownloadError(
                    "could not read the torrent response from Prowlarr") from err
            payload = b"".join(chunks)
            _close_response(response)
            if not _is_torrent_payload(payload):
                raise ProwlarrDownloadError(
                    "Prowlarr did not return a valid torrent file")
            return payload
        raise ProwlarrDownloadError(
            "Prowlarr returned too many redirects for the torrent")

    @staticmethod
    def _to_release(row: dict, privacy: dict[int, bool] | None = None) -> Release:
        # A literal magnet is preferred because it carries no credential at all.
        #
        # But it was previously the ONLY thing accepted, and that quietly broke
        # far more than it protected: usenet has no magnet equivalent, so every
        # NZB result was refused, and so was any torrent offering only a
        # .torrent link. Prowlarr's own URL carries its API key, which is fine
        # to hand to a download client server-side -- that is exactly what
        # Radarr and Sonarr do -- as long as it never reaches a browser or a
        # log. sanitise_for_display is what enforces that at the boundary.
        indexer_id = row.get("indexerId")
        private = bool((privacy or {}).get(
            int(indexer_id) if indexer_id is not None else -1, False))
        download_url = _download_link(row, private=private)

        # The page a person can read about the release, distinct from the
        # link a client downloads. infoUrl is Prowlarr's own name for it.
        info_url = str(row.get("infoUrl") or row.get("commentUrl") or "")
        if not info_url.startswith(("http://", "https://")):
            info_url = ""

        return Release(
            # Indexers HTML-escape titles more often than they should, and
            # "Ratchet &amp; Clank" matches nothing anybody asked for.
            title=html.unescape(row.get("title") or ""),
            size=int(row.get("size") or 0),
            seeders=int(row.get("seeders") or 0),
            categories=tuple(
                int(c["id"]) for c in (row.get("categories") or []) if c.get("id") is not None
            ),
            download_url=download_url,
            protocol=(row.get("protocol") or "torrent").lower(),
            indexer=row.get("indexer") or "",
            private=private,
            info_url=info_url,
            published=published_iso(row.get("publishDate")),
        )

    def indexers(self) -> list[dict]:
        """What Prowlarr has configured, for the Indexers page.

        Read-only on purpose. Prowlarr owns indexer configuration; duplicating
        add/remove here would give two places to edit one thing and no way to
        tell which had won.
        """
        url = f"{self._config.base_url.rstrip('/')}/api/v1/indexer"
        response = self._requests.get(self._session, url, headers={"X-Api-Key": self._config.api_key},
                                     timeout=self._config.timeout)
        response.raise_for_status()
        configured = set(self._config.indexer_ids)
        out = []
        for row in response.json():
            if not isinstance(row, dict):
                continue
            cats = [c.get("name", "") for c in (row.get("capabilities") or {})
                    .get("categories", []) if isinstance(c, dict)]
            enabled = bool(row.get("enable", False))
            out.append({
                "id": row.get("id"),
                "name": row.get("name", ""),
                "protocol": row.get("protocol", ""),
                "enable": enabled,
                # Whether ROMarr's searches reach it. Prowlarr searches its
                # enabled indexers, narrowed to the indexerIds ROMarr sends
                # when the entry names some (ReleaseSearchService.Dispatch),
                # so "enable" alone reads as every indexer being searched.
                "searched": enabled and (not configured or row.get("id") in configured),
                # Shown because it explains ranking: a private tracker's
                # low-seeder results are kept where a public one's are not.
                "privacy": row.get("privacy", ""),
                "categories": [c for c in cats if c][:4],
            })
        return out

    def grab(self, guid: str, indexer_id: int) -> bool:
        """Ask Prowlarr to push a release to its configured download client.

        This is the safe path for results with no plain magnet: Prowlarr already
        holds the credentials for both the indexer and the download client, so
        nothing sensitive has to travel through ROMarr.
        """
        url = self._url("search")
        response = self._session.post(
            url,
            headers={"X-Api-Key": self._config.api_key},
            json={"guid": guid, "indexerId": indexer_id},
            timeout=self._config.timeout,
        )
        if response.status_code >= 400:
            log.warning("prowlarr grab failed: %s %s", response.status_code, response.text[:200])
            return False
        return True


@dataclass(frozen=True)
class TorznabConfig:
    base_url: str
    api_key: str
    name: str = "Torznab"
    categories: tuple[int, ...] = SEARCH_CATEGORIES
    protocol: str = "torrent"       # "torrent" for torznab, "usenet" for newznab
    private: bool = False
    timeout: int = 60


class Torznab:
    """A single Torznab or Newznab indexer, queried directly.

    Prowlarr is still the recommended way to add a tracker -- it maintains the
    definitions, handles logins and Cloudflare, and one credential set serves
    every *arr on the network. This exists because ROMarr already offered
    `torznab` and `newznab` indexer types and could test them, but searched
    only Prowlarr: an operator could configure an indexer, see Test pass, and
    then never get a single result from it. Dead configuration that reports
    itself as healthy is worse than no configuration at all.

    Both protocols share this shape. The only differences are the default
    category set and which download client the results are handed to, and both
    are carried on the config rather than branched on here.
    """

    # Torznab and Newznab publish their per-item extras in namespaced <attr>
    # elements with the same name/value shape, so both are read identically.
    _ATTR_SUFFIX = "attr"

    def __init__(self, config: TorznabConfig, session: requests.Session | None = None):
        """Initialize Torznab client with optional shared HTTP session."""
        self._config = config
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._requests = _IndexerRequests()

    @property
    def name(self) -> str:
        return self._config.name

    def _response(self, **params):
        base = self._config.base_url.rstrip("/")
        query = urlencode({**params, "apikey": self._config.api_key}, doseq=True)
        response = self._requests.get(self._session, f"{base}?{query}", timeout=self._config.timeout)
        response.raise_for_status()
        return response

    def _get(self, **params) -> str:
        return self._response(**params).text

    def search(self, term: str, *, limit: int = 100) -> list[Release]:
        """Search the indexer; a Newznab error document raises IndexerRefused."""
        response = self._response(t="search", q=term, limit=limit,
                                  cat=",".join(str(c) for c in self._config.categories))
        _raise_for_newznab_error(response)
        return self.parse(response.text)

    def caps(self) -> bool:
        """Whether the indexer answers a capabilities query.

        `t=caps` needs no search term, so it exercises the URL and the API key
        without asking the site to run a real query.
        """
        self._get(t="caps")
        return True

    def parse(self, body: str) -> list[Release]:
        """Turn a Torznab/Newznab RSS body into releases.

        Separated from the fetch so it is testable without a network, which is
        the only way this parser gets exercised against the shapes that
        actually break it -- a missing size, a bare infohash, several category
        attributes on one item.
        """
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(body)
        except ET.ParseError as err:
            log.warning("%s returned unparseable xml: %s", self._config.name, err)
            return []

        out = []
        for item in root.iter():
            if not item.tag.endswith("item"):
                continue
            out.append(self._item_to_release(item))
        return [r for r in out if r.title]

    def _item_to_release(self, item) -> Release:
        def text(tag: str) -> str:
            for child in item:
                if child.tag.split("}")[-1] == tag and child.text:
                    return child.text.strip()
            return ""

        attrs: dict[str, list[str]] = {}
        for child in item:
            if not child.tag.split("}")[-1].endswith(self._ATTR_SUFFIX):
                continue
            key = (child.get("name") or "").lower()
            if key:
                attrs.setdefault(key, []).append(child.get("value") or "")

        def attr(name: str) -> str:
            values = attrs.get(name) or []
            return values[0] if values else ""

        def as_int(value: str) -> int:
            try:
                return int(float(value))
            except (TypeError, ValueError):
                return 0

        categories = tuple(
            c for c in (as_int(v) for v in attrs.get("category", [])) if c
        )

        # An enclosure url is the conventional place for the .torrent or .nzb;
        # <link> is the fallback and is sometimes a details page.
        enclosure = ""
        enclosure_type = ""
        for child in item:
            if child.tag.split("}")[-1] == "enclosure" and child.get("url"):
                enclosure = child.get("url")
                enclosure_type = child.get("type") or ""
                break

        row = {
            "title": text("title"),
            "magnetUrl": attr("magneturl"),
            "downloadUrl": enclosure or text("link"),
            "guid": text("guid"),
            "infoHash": attr("infohash"),
        }

        # Torznab's <comments> is the release's page; a plain-http guid is
        # the conventional fallback. Either is safe for a browser, which the
        # download link is not.
        info_url = text("comments") or ""
        if not info_url.startswith(("http://", "https://")):
            guid = text("guid") or ""
            info_url = guid if guid.startswith(("http://", "https://")) else ""

        # The protocol is read from the raw link, before _download_link can
        # rewrite it: an NZB in a Torznab feed belongs to the Usenet client.
        protocol = self._config.protocol
        if is_nzb_link(row["downloadUrl"], enclosure_type):
            protocol = "usenet"

        return Release(
            title=html.unescape(row["title"]),
            size=as_int(attr("size")) or as_int(text("size")),
            seeders=as_int(attr("seeders")),
            categories=categories,
            # A Usenet release is fetched from its NZB; _download_link prefers
            # a magnet, which a Usenet client cannot use.
            download_url=(row["downloadUrl"] if protocol == "usenet"
                          else _download_link(row, private=self._config.private)),
            protocol=protocol,
            indexer=self._config.name,
            private=self._config.private,
            info_url=info_url,
            published=published_iso(attr("usenetdate") or text("pubDate")),
        )


@dataclass
class TorrentRssConfig:
    url: str
    name: str = "Torrent RSS"
    private: bool = False
    timeout: int = 60


class TorrentRss:
    """A plain RSS feed of torrents, as Radarr's "Torrent RSS Feed" offers.

    No API, no key, no categories -- which is the whole difficulty. Everything
    downstream assumes Newznab-shaped metadata, and the two fields a bare feed
    does not carry are the two that decide whether a release survives:

      * **Category.** `is_game_release` rejects anything without one, so every
        result from a feed would be discarded before it was ever scored. The
        feed is a game feed because the operator pointed ROMarr at it; that
        decision is what the category records.
      * **Seeders.** A feed does not publish them. Reporting 0 would read as
        "dead torrent" on a public tracker and be rejected outright, so a feed
        reports its items as if private -- keep it, rank it low, let the title
        and size decide.

    `search()` filters client-side. A feed has no query interface at all, so
    the alternative is handing the scorer the entire feed for every request.
    """

    def __init__(self, config: TorrentRssConfig,
                 session: requests.Session | None = None):
        """Initialize TorrentRss feed client with optional shared HTTP session."""
        self._config = config
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._requests = _IndexerRequests()

    @property
    def name(self) -> str:
        return self._config.name

    def _body(self) -> str:
        response = self._requests.get(self._session, self._config.url,
                                     timeout=self._config.timeout)
        response.raise_for_status()
        return response.text

    def caps(self) -> bool:
        """A feed that parses to at least a well-formed document is reachable."""
        self._body()
        return True

    def search(self, term: str, *, limit: int = 100) -> list[Release]:
        wanted = [w for w in _normalise_words(term) if len(w) > 2]
        out = []
        for release in self.parse(self._body()):
            haystack = " ".join(_normalise_words(release.title))
            if all(w in haystack for w in wanted):
                out.append(release)
            if len(out) >= limit:
                break
        return out

    def parse(self, body: str) -> list[Release]:
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(body or "")
        except ET.ParseError:
            log.warning("%s returned a feed that is not XML", self.name)
            return []

        out = []
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            enclosure = item.find("enclosure")
            link = ""
            size = 0
            if enclosure is not None:
                link = (enclosure.get("url") or "").strip()
                try:
                    size = int(enclosure.get("length") or 0)
                except ValueError:
                    size = 0
            if not link:
                link = (item.findtext("link") or "").strip()
            if not title or not link:
                continue
            out.append(Release(
                title=html.unescape(title), size=size,
                # See the class docstring: a feed publishes no seeder count,
                # and 0 on a public tracker means "dead".
                seeders=1,
                categories=(SEARCH_CATEGORIES[0],),
                download_url=link, protocol="torrent",
                indexer=self.name, private=True,
                published=published_iso(item.findtext("pubDate")),
            ))
        return out


@dataclass
class TorrentPotatoConfig:
    url: str
    name: str = "TorrentPotato"
    user: str = ""
    passkey: str = ""
    private: bool = True
    timeout: int = 60


class TorrentPotato:
    """The TorrentPotato JSON API, as Radarr offers it.

    A small JSON protocol a handful of private trackers expose directly. Its
    one trap is `size`, which is **megabytes** -- reading it as bytes turns a
    3 MB SNES release into 3 bytes, which the scorer rejects as "too small to
    be a ROM". The indexer would return results, every one would be discarded,
    and nothing would say why.
    """

    def __init__(self, config: TorrentPotatoConfig,
                 session: requests.Session | None = None):
        """Initialize TorrentPotato client with optional shared HTTP session."""
        self._config = config
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._requests = _IndexerRequests()

    @property
    def name(self) -> str:
        return self._config.name

    def _get(self, **params) -> dict:
        query = urlencode({**params, "user": self._config.user,
                           "passkey": self._config.passkey})
        response = self._requests.get(self._session,
            f"{self._config.url.rstrip('/')}?{query}",
            timeout=self._config.timeout)
        response.raise_for_status()
        return response.json()

    def caps(self) -> bool:
        self._get(t="search", q="")
        return True

    def search(self, term: str, *, limit: int = 100) -> list[Release]:
        return self.parse(self._get(t="search", q=term))[:limit]

    def parse(self, body) -> list[Release]:
        rows = (body or {}).get("results") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            return []
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            link = str(row.get("download_url") or "").strip()
            title = str(row.get("release_name") or "").strip()
            if not link or not title:
                continue
            try:
                megabytes = float(row.get("size") or 0)
            except (TypeError, ValueError):
                megabytes = 0.0
            out.append(Release(
                title=title,
                size=int(megabytes * 1024 * 1024),
                seeders=int(row.get("seeders") or 0),
                categories=(SEARCH_CATEGORIES[0],),
                download_url=link, protocol="torrent",
                indexer=self.name, private=self._config.private,
            ))
        return out


def _normalise_words(text: str) -> list[str]:
    import re

    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split()


def driver_for(kind: str) -> str:
    """Which client family a stored indexer type belongs to."""
    return INDEXER_TYPES.get(str(kind or "").lower(), {}).get("driver", "")


def build_indexer(cfg: dict):
    """A searchable client for a stored indexer entry, or None.

    Prowlarr entries return None: they are driven by the Prowlarr class, which
    the service holds separately because it aggregates many indexers rather
    than being one. Searching it here as well would search it twice.

    Everything else is dispatched on the type's declared driver rather than on
    its name, which is what lets Jackett, NZBHydra2, Cardigann and Bitmagnet be
    four rows in a table instead of four clients: they are all Torznab or
    Newznab underneath, and the differences that matter -- default port, URL
    shape, whether a key is required -- are configuration, not code.
    """
    kind = str(cfg.get("type") or "").lower()
    driver = driver_for(kind)
    if driver in ("", "prowlarr") or not cfg.get("url"):
        return None
    spec = INDEXER_TYPES[kind]
    name = cfg.get("name") or spec["label"]
    timeout = indexer_timeout(cfg)

    if driver == "rss":
        return TorrentRss(TorrentRssConfig(
            url=cfg["url"], name=name,
            private=bool(cfg.get("private", True)), timeout=timeout))
    if driver == "hydra":
        from .hydra import HydraSource, HydraSourceConfig

        return HydraSource(HydraSourceConfig(
            url=cfg["url"], name=name,
            categories=tuple(indexer_categories(cfg)), timeout=timeout))
    if driver == "potato":
        return TorrentPotato(TorrentPotatoConfig(
            url=cfg["url"], name=name,
            user=str(cfg.get("user") or ""),
            passkey=str(cfg.get("passkey") or ""),
            private=bool(cfg.get("private", True)), timeout=timeout))

    categories = tuple(indexer_categories(cfg)) or SEARCH_CATEGORIES
    return Torznab(TorznabConfig(
        base_url=cfg.get("url", ""),
        api_key=cfg.get("api_key", ""),
        name=name,
        categories=categories,
        protocol=spec["protocol"] if spec["protocol"] != "any" else "torrent",
        private=bool(cfg.get("private", False)), timeout=timeout,
    ))


def sanitise_for_display(url: str) -> str:
    """Strip an api key from a URL before it is logged or shown.

    Prowlarr embeds its key in download links; this exists so a stray log line
    or an API response cannot leak it.
    """
    if not url:
        return ""
    import re

    return re.sub(r"(?i)(apikey|api_key)=[^&]*", r"\1=<redacted>", url)



# --- indexer configuration schema ------------------------------------------
#
# Radarr and Sonarr let you add an indexer directly -- Newznab for usenet,
# Torznab for torrents -- as well as pointing at Prowlarr. ROMarr read
# Prowlarr and nothing else, which meant an operator with a single indexer had
# to run Prowlarr to use it at all.
#
# Both are Newznab-shaped: a base URL, an API key and a category list. The only
# difference is which protocol the results are, which is why one schema covers
# both.

INDEXER_FIELD = lambda name, label, kind="text", default="", **kw: {  # noqa: E731
    "name": name, "label": label, "type": kind, "default": default, **kw
}

_TIMEOUT_FIELD = INDEXER_FIELD(
    "timeout", "Request timeout (seconds)", "int", 60,
    help="Per-indexer HTTP timeout, from 1 to 300 seconds")

# 1000-1999 is console, 4050-4069 is PC games. Anything else is not a game and
# would only add noise to the ranking.
DEFAULT_GAME_CATEGORIES = "1000,1010,1020,1030,1040,1050,1060,1070,1080,4050"

_INDEXER_COMMON = [
    _TIMEOUT_FIELD,
    INDEXER_FIELD("name", "Name"),
    INDEXER_FIELD("enable", "Enable", "bool", True),
    INDEXER_FIELD("url", "URL", help="Base URL, e.g. https://indexer.example/api"),
    INDEXER_FIELD("api_key", "API Key", "secret"),
    INDEXER_FIELD("categories", "Categories", default=DEFAULT_GAME_CATEGORIES,
                  help="Newznab category ids, comma separated"),
    INDEXER_FIELD("priority", "Priority", "int", 25,
                  help="Lower is preferred when two indexers both have a release"),
    # Private trackers are ranked differently -- a result with no seeders is
    # kept rather than discarded, and a magnet is never rebuilt from a bare
    # infohash because a private torrent announces only to its own tracker.
    # Prowlarr reports this per indexer; an indexer added directly here has to
    # be told.
    INDEXER_FIELD("private", "Private tracker", "bool", False,
                  help="Keep low-seeder results and never rebuild a public magnet"),
]

def _family(url_default: str, url_help: str, *, key_required: bool = True,
            private_default: bool = False) -> list[dict]:
    """The common field list, with the product's own URL default and hint.

    The hint is the point. Every one of these products speaks Torznab or
    Newznab, so the code is identical -- what differs is the URL an operator
    has to type, and getting it wrong is by far the most common way one of
    these ends up configured, tested and returning nothing.
    """
    fields = []
    for field in _INDEXER_COMMON:
        field = dict(field)
        if field["name"] == "url":
            field.update(default=url_default, help=url_help)
        elif field["name"] == "api_key":
            field["required"] = key_required
        elif field["name"] == "private":
            field["default"] = private_default
        fields.append(field)
    return fields


INDEXER_TYPES = {
    "prowlarr": {
        "label": "Prowlarr",
        "protocol": "any",
        "driver": "prowlarr",
        "managed": True,
        "help": "Aggregates every tracker you configure in it. Recommended.",
        "fields": [
            _TIMEOUT_FIELD,
            INDEXER_FIELD("name", "Name", default="Prowlarr"),
            INDEXER_FIELD("enable", "Enable", "bool", True),
            INDEXER_FIELD("url", "URL", default="http://localhost:9696"),
            INDEXER_FIELD("api_key", "API Key", "secret"),
            INDEXER_FIELD(
                "indexer_ids",
                "Prowlarr Indexer IDs (optional)",
                default="",
                help="Comma-separated Prowlarr indexer IDs to search (e.g. 3, 7). "
                     "Leave empty to search all Prowlarr indexers. Click Test to list available IDs.",
            ),
            INDEXER_FIELD(
                "search_other",
                'Include "Other" category',
                "bool",
                True,
                help='Also query Prowlarr Other/PC categories (8000, 4000) for untagged ROMs. '
                     'Turn off to roughly double Prowlarr search speed when your trackers categorize games cleanly.',
            ),
        ],
    },
    # -- aggregators and proxies, all Torznab/Newznab underneath -------------
    "jackett": {
        "label": "Jackett",
        "protocol": "torrent",
        "driver": "torznab",
        "help": "The long-standing Prowlarr alternative. Caches queries and "
                "carries definitions for obscure trackers Prowlarr dropped.",
        "fields": _family(
            "http://localhost:9117/api/v2.0/indexers/all/results/torznab/",
            "Jackett's Torznab endpoint, NOT its homepage. `/indexers/all/` "
            "searches every tracker at once; swap `all` for a tracker id to "
            "search just that one."),
    },
    "nzbhydra2": {
        "label": "NZBHydra2",
        "protocol": "usenet",
        "driver": "torznab",
        "help": "Usenet-focused aggregator. Merges and dedupes across several "
                "Newznab indexers.",
        "fields": _family(
            "http://localhost:5076/api",
            "NZBHydra2's Newznab endpoint. Use /torznab/api instead if you "
            "want its torrent results."),
    },
    "cardigann": {
        "label": "Cardigann",
        "protocol": "torrent",
        "driver": "torznab",
        "help": "Definition-driven proxy for trackers Jackett and Prowlarr do "
                "not carry.",
        "fields": _family(
            "http://localhost:5060/torznab/",
            "Cardigann's Torznab endpoint, with the indexer name appended.",
            private_default=True),
    },
    "bitmagnet": {
        "label": "Bitmagnet",
        "protocol": "torrent",
        "driver": "torznab",
        "help": "Self-hosted DHT crawler. Indexes the network directly, so it "
                "depends on no third-party tracker at all.",
        "fields": _family(
            "http://localhost:3333/torznab",
            "Bitmagnet's Torznab endpoint.",
            # It crawls the DHT itself, so there is nobody to authenticate to.
            # Demanding a key would make a correct setup look broken.
            key_required=False),
    },
    # -- raw protocols -------------------------------------------------------
    "torznab": {"label": "Torznab", "protocol": "torrent", "driver": "torznab",
                "help": "Any Torznab-compatible indexer.",
                "fields": _INDEXER_COMMON},
    "newznab": {"label": "Newznab", "protocol": "usenet", "driver": "torznab",
                "help": "Any Newznab-compatible usenet indexer.",
                "fields": _INDEXER_COMMON},
    "torrentrss": {
        "label": "Torrent RSS Feed",
        "protocol": "torrent",
        "driver": "rss",
        "help": "A plain RSS feed of torrents. No query interface, so ROMarr "
                "filters it here.",
        "fields": [
            _TIMEOUT_FIELD,
            INDEXER_FIELD("name", "Name", default="Torrent RSS"),
            INDEXER_FIELD("enable", "Enable", "bool", True),
            INDEXER_FIELD("url", "Feed URL",
                          help="The RSS URL, including any passkey it needs"),
            INDEXER_FIELD("priority", "Priority", "int", 25),
            INDEXER_FIELD("private", "Private tracker", "bool", True),
        ],
    },
    "hydra": {
        "label": "Hydra Launcher source",
        "protocol": "any",
        "driver": "hydra",
        "help": "A public list of games and download links made for Hydra "
                "Launcher; no account or API key. Paste its .json address and "
                "press Test: it says what the list holds and which download "
                "client each kind of link goes to (magnets to a torrent "
                "client, file links to Direct HTTP or Mister Download Manager, "
                "file-host links to Real-Debrid or AllDebrid).",
        "fields": [
            INDEXER_FIELD("name", "Name", default="Hydra source"),
            INDEXER_FIELD("enable", "Enable", "bool", True),
            INDEXER_FIELD("url", "Source URL",
                          help="The address of the source's .json file, for example "
                               "one listed on library.hydra.wiki"),
            {**_TIMEOUT_FIELD, "advanced": True},
            INDEXER_FIELD("categories", "Categories", default="", advanced=True,
                          help="Leave empty: rows with a platform are filed as console "
                               "(1000), rows without as PC (4050)"),
            INDEXER_FIELD("priority", "Priority", "int", 25, advanced=True),
        ],
    },
    "torrentpotato": {
        "label": "TorrentPotato",
        "protocol": "torrent",
        "driver": "potato",
        "help": "The TorrentPotato JSON API, exposed by a few private "
                "trackers directly.",
        "fields": [
            _TIMEOUT_FIELD,
            INDEXER_FIELD("name", "Name", default="TorrentPotato"),
            INDEXER_FIELD("enable", "Enable", "bool", True),
            INDEXER_FIELD("url", "URL"),
            INDEXER_FIELD("user", "Username"),
            INDEXER_FIELD("passkey", "Passkey", "secret"),
            INDEXER_FIELD("priority", "Priority", "int", 25),
            INDEXER_FIELD("private", "Private tracker", "bool", True),
        ],
    },
}


def indexer_categories(cfg: dict) -> list[int]:
    """Parse the category field, ignoring anything that is not a number."""
    out = []
    for part in str(cfg.get("categories") or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


SECRET_PLACEHOLDER = "********"


def secret_field_names() -> set[str]:
    """Every field name that is a secret in *any* indexer type.

    Deliberately the union rather than the current type's own fields.
    Redaction used to consult only the configured type, so a key that arrived
    under one shape and stayed after the type changed -- an operator switching
    a Torznab entry to a Torrent RSS feed, say -- was no longer a declared
    field and went to the browser in the clear. The set of names that are
    *ever* credentials is small and stable; the set a given row happens to
    carry is neither.
    """
    return {f["name"] for spec in INDEXER_TYPES.values()
            for f in spec.get("fields", []) if f["type"] == "secret"}


def redact_indexer(cfg: dict) -> dict:
    """An indexer configuration safe to send to a browser."""
    secrets = secret_field_names()
    return {
        k: (SECRET_PLACEHOLDER if k in secrets and v else v)
        for k, v in cfg.items()
    }


def merge_indexer_secrets(new: dict, old: dict | None) -> dict:
    """Keep the stored credential when an indexer form sends the placeholder.

    The mirror of downloaders.merge_secrets, against INDEXER_TYPES: an edit
    form shows `********` for the API key, and saving or testing that verbatim
    would send eight asterisks to Prowlarr/Jackett as the credential -- a 401
    reported as "Rejected the API key" for a key that was never wrong. The
    downloaders version cannot cover this: it reads CLIENT_TYPES, whose specs
    know nothing of indexer types, so for a `prowlarr` body it merged no
    fields at all and the placeholder was stored as the real key.

    Union of every indexer secret name (same reasoning as redact_indexer),
    so a field carried over from a previous type is kept too.
    """
    if not old:
        return new
    for name in secret_field_names():
        if new.get(name) in (SECRET_PLACEHOLDER, "", None):
            new[name] = old.get(name, "")
    return new
