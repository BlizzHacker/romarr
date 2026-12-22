"""Paste a link: turn one pasted URL or magnet into a release (#593).

Sonarr and Radarr take a release from outside their indexers with
`POST /api/v3/release/push`. ROMarr's `POST /api/v1/release/push` does the
same: the link becomes a `selection.Release` from the "pasted link" indexer
and goes through `ROMarr.grab`, so the queue, History, retries, the retain
setting and the import apply exactly as for a release an indexer returned.

Everything here is pure: it checks the request and works out where the link
goes, and never touches a download client. A request it refuses is refused
before any client is called.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

from . import hydra
try:
    from . import hosters
except ImportError:  # stripped from App Store bundle until rom-hub-hosters is installed
    hosters = None  # type: ignore[assignment]
from .selection import Release

#: Allowed explicit `protocol` overrides on `POST /api/v1/release/push`.
PROTOCOLS = frozenset({"direct", "hoster", "torrent", "usenet"})

#: Longest link accepted. A signed S3 URL runs to a few kilobytes; anything
#: longer is not a download link.
MAX_URL_LENGTH = 8192

#: Largest size accepted, in bytes (4 TiB).
MAX_SIZE = 4 * 1024 ** 4

#: The indexer name a pasted release carries in Queue and History.
INDEXER = "pasted link"

#: Longest title kept, matching the queue's game name limit.
MAX_TITLE_LENGTH = 200


class PushError(ValueError):
    """A pasted link that cannot be grabbed, with the reason to show."""


@dataclass(frozen=True)
class Push:
    """One checked paste-a-link request."""

    download_url: str
    platform: str
    title: str
    game: str
    size: int
    protocol: str

    def release(self) -> Release:
        """The release `ROMarr.grab` takes."""
        return Release(title=self.title, size=self.size, seeders=0, categories=(),
                       download_url=self.download_url, protocol=self.protocol,
                       indexer=INDEXER, torrent_privacy_unknown=self.protocol == "torrent")


def _has_unsafe_characters(text: str) -> bool:
    """Whitespace or a control character anywhere in `text`."""
    return any(ch.isspace() or ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in text)


def check_url(url) -> str:
    """The link, or `PushError` saying why it is not one ROMarr can grab."""
    if not isinstance(url, str) or not url:
        raise PushError("download_url is required")
    if len(url) > MAX_URL_LENGTH:
        raise PushError(f"download_url is longer than {MAX_URL_LENGTH} characters")
    if _has_unsafe_characters(url):
        raise PushError("download_url must not contain spaces or control characters")
    lowered = url.lower()
    if lowered.startswith("magnet:"):
        if not lowered.startswith("magnet:?"):
            raise PushError("a magnet link starts with magnet:?")
        return url
    if not lowered.startswith(("http://", "https://")):
        raise PushError("download_url must be a magnet: link or an http(s) URL")
    try:
        parts = urlsplit(url)
    except ValueError as err:
        raise PushError(f"download_url is not a valid URL: {err}") from err
    if not parts.hostname:
        raise PushError("download_url has no host")
    return url


def check_size(size) -> int:
    """The size in bytes (0 when not given), or `PushError`."""
    if size is None:
        return 0
    # bool is an int in Python; True is not a size.
    if isinstance(size, bool) or not isinstance(size, int):
        raise PushError("size must be a whole number of bytes")
    if size < 0:
        raise PushError("size must not be negative")
    if size > MAX_SIZE:
        raise PushError("size is larger than 4 TiB")
    return size


def check_protocol(protocol) -> str | None:
    """Explicit protocol override (`direct`, `hoster`, `torrent`, `usenet`), or None."""
    if protocol is None:
        return None
    if not isinstance(protocol, str):
        raise PushError("protocol must be one of: direct, hoster, torrent, usenet")
    cleaned = protocol.strip().lower()
    if not cleaned:
        return None
    if cleaned not in PROTOCOLS:
        raise PushError("protocol must be one of: direct, hoster, torrent, usenet")
    return cleaned


def protocol_for(url: str) -> str:
    """Where a link goes: `usenet`, `torrent`, `direct` or `hoster`.

    The URL's path (or signed `response-content-disposition` file name) decides
    first: an `.nzb` is a Usenet job and a `.torrent` a torrent, whatever host
    serves it. Otherwise `hydra.link_kind` decides, as it does for a Hydra
    source's rows: a magnet is a torrent, a file on a known file host goes to
    the file-host route, a URL that names a file is a direct download, and
    anything else falls back to the file-host route.
    """
    if not url.lower().startswith("magnet:"):
        path = urlsplit(url).path.lower()
        disp = hosters.disposition_filename(url).lower()
        if path.endswith(".nzb") or disp.endswith(".nzb"):
            return "usenet"
        if path.endswith(".torrent") or disp.endswith(".torrent"):
            return "torrent"
    return hydra.link_kind(url) or "hoster"


def default_title(url: str) -> str:
    """A title for a link sent without one: the magnet's `dn` or the file name.

    For signed cloud URLs whose path is an opaque object id, the file name in
    `response-content-disposition` is preferred over the path segment. The case
    is kept: `Phantasy Star IV (USA).zip` is matched to its queue row and
    renamed by the title, and lower-casing it would lose the region tag's
    capitals for no reason.
    """
    if url.lower().startswith("magnet:"):
        query = url.split("?", 1)[1] if "?" in url else ""
        names = parse_qs(query).get("dn") or []
        name = names[0].strip() if names else ""
        return name[:MAX_TITLE_LENGTH] or "Pasted magnet"
    parts = urlsplit(url)
    name = hosters.disposition_filename(url) or unquote(PurePosixPath(parts.path).name).strip()
    return (name or parts.hostname or "Pasted link")[:MAX_TITLE_LENGTH]


def parse(body) -> Push:
    """Check a `POST /api/v1/release/push` body. Raises `PushError`."""
    if not isinstance(body, dict):
        raise PushError("send a JSON object")
    url = check_url(body.get("download_url"))
    platform = body.get("platform")
    if not isinstance(platform, str) or not platform.strip():
        raise PushError("platform is required: a download without one cannot be imported")
    title = body.get("title")
    game = body.get("game")
    for label, value in (("title", title), ("game", game)):
        if value is not None and not isinstance(value, str):
            raise PushError(f"{label} must be a string")
        if isinstance(value, str) and _has_unsafe_characters(value.replace(" ", "")):
            raise PushError(f"{label} must not contain control characters")
    title = (title or "").strip()[:MAX_TITLE_LENGTH] or default_title(url)
    game = (game or "").strip()[:MAX_TITLE_LENGTH] or title
    protocol = check_protocol(body.get("protocol")) or protocol_for(url)
    return Push(download_url=url, platform=platform.strip(), title=title, game=game,
                size=check_size(body.get("size")), protocol=protocol)
