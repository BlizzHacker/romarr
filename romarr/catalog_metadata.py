"""Opt-in LaunchBox offline catalog and credential-scoped MobyGames v2 lookup."""
from __future__ import annotations

import collections
import contextlib
from dataclasses import dataclass, field
import datetime
import email.utils
import html
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import unicodedata
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from xml.etree import ElementTree
import zipfile

import requests

from .frontends import LAUNCHBOX_PLATFORMS
from .metadata import FAILED_AUTH, FAILED_NETWORK, FAILED_QUOTA, GameInfo, PROVIDERS, note_provider_failure
from .platforms import resolve

log = logging.getLogger(__name__)
LB_ARCHIVE = "https://gamesdb.launchbox-app.com/Metadata.zip"
LB_ASSETS = "https://images.launchbox-app.com/"
LB_HOME = "https://gamesdb.launchbox-app.com/"
LB_WEEK = 7 * 86400
LB_RETRY = 6 * 3600
LB_MAX_ZIP = 192 * 1024 * 1024
LB_MAX_XML = 768 * 1024 * 1024
LB_MAX_RECORDS = 6_000_000
#: Stored as the index's `PRAGMA user_version`. Raise it whenever `_key` or the
#: index layout changes: an index built by an older release is then rebuilt on
#: the next check instead of being kept until LaunchBox publishes a new archive.
LB_INDEX_VERSION = 2
MOBY_HOST = "https://api.mobygames.com/v2/games"
MOBY_BYTES = 2 * 1024 * 1024
MOBY_SPACING = 10
MOBY_CACHE_ITEMS = 512
MOBY_CREDENTIAL_SCOPES = 128
MOBY_PREVIEW_SCOPES = 16
MOBY_CACHE_TTL = 3600
MOBY_PREVIEW_TTL = 300
CHUNK = 64 * 1024


class CatalogError(ValueError):
    pass


def _drop_latin_marks(text: str) -> str:
    """Remove accents from Latin letters, so "Pokémon" and "Pokemon" share a key.

    No-Intro names and release titles mostly spell Latin titles without
    accents; LaunchBox and MobyGames keep them. Marks on other scripts (the
    dakuten that tells ガ from カ) distinguish words and are kept.
    """
    kept: list[str] = []
    for char in unicodedata.normalize("NFKD", text):
        if (unicodedata.combining(char) and kept
                and unicodedata.name(kept[-1], "").startswith("LATIN ")):
            continue
        kept.append(char)
    return "".join(kept)


def _lb_key(value: str) -> str:
    return _key(_drop_latin_marks(str(value or "")))


def _key(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join("".join(char if char.isalnum() else
                            (f" {char} " if char in "+&" else " ")
                            for char in text).split())


_LB_EXTRA = {"win": "Windows", "switch": "Nintendo Switch", "switch-2": "Nintendo Switch 2",
             "psp": "Sony PSP", "atari-st": "Atari ST", "msx": "Microsoft MSX",
             "msx2": "Microsoft MSX2"}
_MOBY_EXTRA = {
    "arcade": ("Arcade",), "win": ("Windows",), "mac": ("Macintosh", "Mac OS", "macOS"),
    "psx": ("PlayStation",), "ps2": ("PlayStation 2",), "ps3": ("PlayStation 3",),
    "ps4": ("PlayStation 4",), "ps5": ("PlayStation 5",), "psvita": ("PS Vita", "PlayStation Vita"),
    "psp": ("PSP", "PlayStation Portable"), "snes": ("SNES", "Super Nintendo Entertainment System"),
    "sfam": ("SNES", "Super Nintendo Entertainment System"),
    "nes": ("NES", "Nintendo Entertainment System"), "famicom": ("NES", "Nintendo Entertainment System"),
    "ngc": ("GameCube", "Nintendo GameCube"), "gb": ("Game Boy",), "gbc": ("Game Boy Color",),
    "gba": ("Game Boy Advance",), "nds": ("Nintendo DS",), "3ds": ("Nintendo 3DS",),
    "switch": ("Nintendo Switch",), "wii": ("Wii",), "wiiu": ("Wii U",), "n64": ("Nintendo 64",),
    "genesis-slash-megadrive": ("Genesis", "Mega Drive"),
    "sms": ("SEGA Master System", "SEGA Master System / Mark III"),
    "saturn": ("SEGA Saturn",), "dc": ("Dreamcast",), "segacd": ("SEGA CD",),
    "xbox": ("Xbox",), "xbox360": ("Xbox 360",), "dos": ("DOS",), "c64": ("Commodore 64",),
    "amiga": ("Amiga",), "atari-st": ("Atari ST",),
}


def _slug(context: dict) -> str:
    platform = str(context.get("platform") or "")[:128]
    if not platform:
        return ""
    # Only explicit slugs and exact fixture-backed display names. The
    # broad search resolver can otherwise guess Sony/Nintendo variants.
    from .platforms import by_slug
    row = by_slug(platform.casefold())
    if row:
        return row.slug
    selected = resolve(platform)
    return selected.slug if selected and _key(selected.name) == _key(platform) else ""


def _bounded(response, output, limit: int, deadline: float) -> None:
    size = str(response.headers.get("Content-Length") or "")
    if size.isdigit() and (len(size) > 12 or int(size) > limit):
        raise CatalogError("Metadata exceeds configured size limits.")
    seen = 0
    for chunk in response.iter_content(CHUNK):
        seen += len(chunk)
        if seen > limit or time.monotonic() > deadline:
            raise CatalogError("Metadata exceeds configured download limits.")
        if chunk:
            output.write(chunk)


def _plain(value, limit=12000) -> str:
    if not isinstance(value, str):
        return ""
    # Descriptions are text in ROMarr; do not carry HTML or attributes to
    # another frontend. The output is also escaped at rendering boundaries.
    value = re.sub(r"<[^>]{0,2048}>", " ", value[:limit * 2])
    return " ".join(html.unescape(value).split())[:limit]


def _date(value: str) -> str:
    value = str(value or "").strip().split("T", 1)[0]
    return value if re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value) else ""


def _lb_image(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_. -]{1,160}\.(?i:jpg|jpeg|png|webp)", value):
        return ""
    if value.startswith(".") or ".." in value:
        return ""
    return LB_ASSETS + quote(value, safe="")


class _BoundedXML:
    """Bound actual decompression and forbid DTD/entity declarations."""
    def __init__(self, stream):
        self.stream = stream
        self.size = 0
        self.tail = b""
        self.deadline = time.monotonic() + 240

    def read(self, count: int) -> bytes:
        data = self.stream.read(count)
        self.size += len(data)
        if self.size > LB_MAX_XML or time.monotonic() > self.deadline:
            raise CatalogError("LaunchBox metadata exceeded the indexing budget.")
        scan = self.tail + data
        if (b"\x00" in data or b"<!DOCTYPE" in scan.upper()
                or b"<!ENTITY" in scan.upper()):
            raise CatalogError("LaunchBox XML must be a UTF-8 document without a DTD.")
        self.tail = scan[-12:]
        return data


def _records(stream):
    root = None
    depth = first = 0
    for event, node in ElementTree.iterparse(_BoundedXML(stream), events=("start", "end")):
        if event == "start":
            depth += 1
            if depth > 16:
                raise CatalogError("LaunchBox XML is nested too deeply.")
            if depth == 1:
                if node.tag != "LaunchBox":
                    raise CatalogError("Unrecognized LaunchBox XML root.")
                root = node
            continue
        if depth == 2:
            first += 1
            if first > LB_MAX_RECORDS:
                raise CatalogError("LaunchBox metadata has too many records.")
            if node.tag in {"Game", "GameImage"}:
                yield node
            root.remove(node)
            node.clear()
        depth -= 1


_SQL = """
CREATE TABLE online (etag TEXT, generation TEXT NOT NULL);
CREATE TABLE games (
    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL,
    summary TEXT, release TEXT, developer TEXT, genres TEXT
);
CREATE TABLE covers (id INTEGER PRIMARY KEY, priority INTEGER NOT NULL, name TEXT NOT NULL);
"""
_LB_PLATFORMS = {_lb_key(name) for name in (*LAUNCHBOX_PLATFORMS.values(), *_LB_EXTRA.values())}
_LB_TYPES = {"box - front": 0, "fanart - box - front": 10,
             "advertisement flyer - front": 20, "box - 3d": 30}
_LB_REGIONS = {"north america": 0, "world": 1, "": 2, "europe": 3, "japan": 4}


def _index(archive: Path, database: Path, etag: str) -> None:
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        selected = [member for member in members if member.filename == "Metadata.xml"]
        if (len(members) > 32 or len(selected) != 1 or selected[0].is_dir()
                or not 0 < selected[0].file_size <= LB_MAX_XML
                or selected[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise CatalogError("Invalid bounded LaunchBox archive.")
        with bundle.open(selected[0]) as stream, contextlib.closing(sqlite3.connect(database)) as db:
            db.execute("PRAGMA max_page_count=262144")
            db.execute(f"PRAGMA user_version={int(LB_INDEX_VERSION)}")
            db.executescript(_SQL)
            games = 0
            for record in _records(stream):
                raw_id = record.findtext("DatabaseID", "")
                if not re.fullmatch(r"[0-9]{1,10}", raw_id):
                    continue
                game_id = int(raw_id)
                if record.tag == "Game":
                    platform = _lb_key(record.findtext("Platform", "")[:100])
                    title = _plain(record.findtext("Name", ""), 300)
                    if platform not in _LB_PLATFORMS or not title:
                        continue
                    db.execute("INSERT OR IGNORE INTO games VALUES (?,?,?,?,?,?,?,?)", (
                        game_id, platform, _lb_key(title), title, _plain(record.findtext("Overview", "")),
                        _date(record.findtext("ReleaseDate", "") or record.findtext("ReleaseYear", "")),
                        _plain(record.findtext("Developer", ""), 400),
                        _plain(record.findtext("Genres", ""), 600)))
                    games += 1
                else:
                    kind = record.findtext("Type", "").casefold()
                    name = record.findtext("FileName", "")
                    if kind not in _LB_TYPES or not _lb_image(name):
                        continue
                    region = record.findtext("Region", "").casefold()
                    priority = _LB_TYPES[kind] + _LB_REGIONS.get(region, 5)
                    db.execute("INSERT INTO covers VALUES (?,?,?) ON CONFLICT(id) DO UPDATE "
                               "SET priority=excluded.priority, name=excluded.name "
                               "WHERE (excluded.priority,excluded.name) < (covers.priority,covers.name)",
                               (game_id, priority, name))
            if not games:
                raise CatalogError("LaunchBox metadata contained no supported games.")
            db.execute("CREATE INDEX titles ON games (platform,key)")
            db.execute("INSERT INTO online VALUES (?,?)", (etag, secrets.token_hex(16)))
            db.commit()


class LaunchBoxCatalog:
    """An atomic on-disk index; lookups never perform a network download."""
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.running = False
        self.retry_at = 0.0
        self.last_failed = False
        self._generation_cache = None

    def _connect(self):
        return sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.4)

    def cover_generation(self, slug: str) -> str:
        """A platform-scoped token that remains stable across a 304 refresh."""
        if not (_LB_EXTRA.get(slug) or LAUNCHBOX_PLATFORMS.get(slug)):
            return ""
        try:
            stat = self.path.stat()
        except OSError:
            return ""
        key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        cached = self._generation_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            with contextlib.closing(self._connect()) as db:
                token = db.execute("SELECT generation FROM online").fetchone()[0]
        except (OSError, sqlite3.Error, TypeError, IndexError):
            # Published legacy catalogs predate generation stamps.
            token = ""
        self._generation_cache = (key, token)
        return token

    def _current_format(self) -> bool:
        """Whether the index on disk was built with this release's keys."""
        try:
            with contextlib.closing(self._connect()) as db:
                return db.execute("PRAGMA user_version").fetchone()[0] == LB_INDEX_VERSION
        except (OSError, sqlite3.Error, TypeError, IndexError):
            return False

    def status(self) -> dict:
        try:
            stamp = self.path.stat().st_mtime
        except OSError:
            stamp = 0
        state = "indexing" if self.running else ("error" if self.last_failed
                                                  else ("ready" if stamp else "waiting"))
        return {"state": state, "available": bool(stamp),
                "updated_at": datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat()
                if stamp else ""}

    def schedule(self) -> str:
        with self.lock:
            if self.running:
                return "LaunchBox catalog refresh already running"
            if time.monotonic() < self.retry_at:
                return "LaunchBox catalog refresh is waiting to retry"
            try:
                if time.time() - self.path.stat().st_mtime < LB_WEEK and self._current_format():
                    return "LaunchBox catalog is current"
            except OSError:
                pass
            self.running = True
            threading.Thread(target=self._background, name="romarr-launchbox-index", daemon=True).start()
            return "LaunchBox catalog refresh started"

    def _background(self) -> None:
        failed = False
        try:
            self._refresh()
        except (CatalogError, OSError, sqlite3.Error, ValueError, zipfile.BadZipFile,
                ElementTree.ParseError, requests.RequestException, RuntimeError) as exc:
            failed = True
            log.warning("LaunchBox catalog update did not finish (%s)", type(exc).__name__)
        finally:
            with self.lock:
                self.last_failed = failed
                self.retry_at = time.monotonic() + LB_RETRY if failed else 0.0
                self.running = False

    def _refresh(self) -> None:
        etag = ""
        try:
            # An index in an older format is rebuilt even when the archive
            # has not changed, so its ETag must not turn the download into a 304.
            if self._current_format():
                with contextlib.closing(self._connect()) as db:
                    etag = db.execute("SELECT etag FROM online").fetchone()[0]
        except (OSError, sqlite3.Error, TypeError, IndexError):
            pass
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".launchbox-", dir=self.path.parent) as folder:
            archive = Path(folder) / "Metadata.zip"
            index = Path(folder) / "index.sqlite3"
            headers = {"Accept-Encoding": "identity"}
            if etag and re.fullmatch(r'[ -~]{1,256}', etag):
                headers["If-None-Match"] = etag
            with requests.get(LB_ARCHIVE, headers=headers, timeout=(5, 12), stream=True,
                              allow_redirects=False) as response:
                if response.status_code == 304 and etag:
                    os.utime(self.path)
                    return
                if response.status_code != 200:
                    raise CatalogError("LaunchBox did not return its archive.")
                tag = response.headers.get("ETag") or ""
                tag = tag if re.fullmatch(r'[ -~]{1,256}', tag) else ""
                with archive.open("wb") as out:
                    _bounded(response, out, LB_MAX_ZIP, time.monotonic() + 180)
            _index(archive, index, tag)
            os.replace(index, self.path)

    def lookup(self, title: str, platform: str) -> GameInfo:
        if not platform or not title:
            return GameInfo()
        if not self.path.is_file():
            note_provider_failure()
            return GameInfo()
        try:
            with contextlib.closing(self._connect()) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == LB_INDEX_VERSION:
                    key = _lb_key
                elif version == 0:
                    # Previous releases did not set user_version. They can
                    # continue answering with their own keys during refresh.
                    key = _key
                else:
                    note_provider_failure()
                    return GameInfo()
                rows = db.execute("SELECT title,summary,release,developer,genres,name "
                                  "FROM games LEFT JOIN covers USING (id) "
                                  "WHERE platform=? AND key=? LIMIT 64",
                                  (key(platform), key(title))).fetchall()
                # Even a punctuation-insensitive bucket can contain two
                # real games. Prefer an unambiguous literal title before
                # accepting a single normalized match.
                literal = unicodedata.normalize("NFC", title).casefold()
                exact = [row for row in rows
                         if unicodedata.normalize("NFC", row[0]).casefold() == literal]
                if exact:
                    rows = exact
        except sqlite3.Error:
            note_provider_failure()
            return GameInfo()
        if len(rows) != 1:
            return GameInfo()   # two same-named entries are not an exact match
        name, summary, released, developer, genres, cover = rows[0]
        return GameInfo(title=name, summary=summary, released=released, developer=developer,
                        genres=tuple(part.strip() for part in (genres or "").split(";") if part.strip()),
                        cover_url=_lb_image(cover or ""), source="LaunchBox Games Database",
                        source_url=LB_HOME)


def _launchbox(cfg: dict, title: str, context: dict) -> GameInfo:
    catalog = context.get("launchbox_catalog")
    slug = _slug(context)
    platform = _LB_EXTRA.get(slug) or LAUNCHBOX_PLATFORMS.get(slug)
    return catalog.lookup(title, platform) if catalog is not None and platform else GameInfo()


def _moby_link(value: object) -> str:
    if not isinstance(value, str) or len(value) > 700:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if (parts.scheme not in {"https", "http"}
            or parts.netloc.casefold() not in {"www.mobygames.com", "mobygames.com"}
            or not parts.path.startswith("/game/")):
        return ""
    return urlunsplit(("https", "www.mobygames.com", parts.path, "", ""))


def _moby_cover(value: object) -> str:
    if not isinstance(value, str) or len(value) > 1024:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    host = parts.netloc.casefold()
    decoded_path = unquote(parts.path)
    if (parts.scheme not in {"http", "https"}
            or host not in {"www.mobygames.com", "mobygames.com", "cdn.mobygames.com"}
            or not parts.path.startswith(("/images/covers/", "/covers/"))
            or ".." in decoded_path or any(ord(char) < 32 or char == "\\" for char in decoded_path)):
        return ""
    return urlunsplit(("https", host, parts.path, "", ""))


def fetch_cover(source: str, value: str, limit: int) -> bytes:
    """Fetch newly supported art without following redirects out of its host."""
    if source == "MobyGames":
        url = _moby_cover(value)
    elif source == "LaunchBox Games Database":
        url = _lb_image(unquote(value.removeprefix(LB_ASSETS))) if value.startswith(LB_ASSETS) else ""
    else:
        url = ""
    if not url or url != value:
        raise CatalogError("Cover is not from the expected catalog origin.")
    output = io.BytesIO()
    with requests.get(url, allow_redirects=False, stream=True, timeout=(3, 8)) as response:
        if response.status_code != 200:
            raise CatalogError("The catalog did not supply its cover.")
        _bounded(response, output, limit, time.monotonic() + 12)
    return output.getvalue()


class _MobyLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # urllib3 DEBUG includes the request target (and therefore its query).
        # Other providers' log statements and normal connection errors remain.
        message = record.getMessage()
        return not ("/v2/games?" in message and "api_key=" in message)


logging.getLogger("urllib3.connectionpool").addFilter(_MobyLogFilter())
_moby_lock = threading.Lock()
_moby_cache: collections.OrderedDict[tuple, tuple[float, GameInfo]] = collections.OrderedDict()


@dataclass(slots=True, eq=False)
class _MobyScope:
    """Private per-credential quota slot; its opaque cache identity carries no secret."""

    _credential: str = field(repr=False)
    identity: object = field(default_factory=object, init=False)
    configured: bool = False
    last_used: float = 0
    next_at: float = 0

    def ttl(self) -> int:
        """Allow longer-lived cached lookups for saved providers than for previews."""
        return MOBY_CACHE_TTL if self.configured else MOBY_PREVIEW_TTL


_moby_scopes: list[_MobyScope] = []


def _moby_scope(key: str, now: float, configured: bool) -> _MobyScope | None:
    """Reuse the quota for equal credentials, never deriving a key from a secret.

    Called under the cache lock. Store only a reference to the existing immutable
    credential string, never a persisted identifier or another encoded copy.
    Unsaved previews cannot allocate a reserved saved-provider slot.
    """
    try:
        encoded = key.encode()
    except UnicodeEncodeError:
        return None
    _moby_scopes[:] = [scope for scope in _moby_scopes
                      if max(scope.next_at, scope.last_used + scope.ttl()) > now]
    configured_count = sum(scope.configured for scope in _moby_scopes)
    for scope in _moby_scopes:
        if secrets.compare_digest(scope._credential.encode(), encoded):
            if configured and configured_count < MOBY_CREDENTIAL_SCOPES:
                scope.configured = True
            return scope
    used = configured_count if configured else len(_moby_scopes) - configured_count
    capacity = MOBY_CREDENTIAL_SCOPES if configured else MOBY_PREVIEW_SCOPES
    if used >= capacity:
        return None  # don't evict a live rate-limit slot to make another upstream call
    scope = _MobyScope(key, configured=configured, last_used=now)
    _moby_scopes.append(scope)
    return scope


def _moby_retry(raw: str) -> float:
    try:
        delay = float(raw) if raw.isdigit() else email.utils.parsedate_to_datetime(raw).timestamp() - time.time()
        return max(MOBY_SPACING, min(delay, 86400.0))
    except (TypeError, ValueError, OverflowError, AttributeError):
        return 60.0


def _moby(cfg: dict, title: str, context: dict) -> GameInfo:
    wanted = _key(title)
    slug = _slug(context)
    platform = _MOBY_EXTRA.get(slug) or ((LAUNCHBOX_PLATFORMS[slug],)
                                         if slug in LAUNCHBOX_PLATFORMS else ())
    names = {_key(p) for p in platform}
    key = cfg.get("api_key")
    if (not isinstance(key, str) or not 1 <= len(key) <= 300 or key == "********"
            or not names or not wanted or len(title) > 128):
        return GameInfo()
    with _moby_lock:
        now = time.monotonic()
        scope = _moby_scope(key, now, context.get("moby_configured") is True)
        if scope is None:
            note_provider_failure()
            return GameInfo()
        cache_key = (scope.identity, slug, wanted)
        cached = _moby_cache.get(cache_key)
        if cached and cached[0] > now:
            scope.last_used = now
            _moby_cache.move_to_end(cache_key)
            return cached[1]
        if scope.next_at > now:
            note_provider_failure()
            return GameInfo()  # no busy-wait inside imports and page requests
        scope.last_used = now
        scope.next_at = now + MOBY_SPACING
    try:
        output = io.BytesIO()
        with requests.get(MOBY_HOST, params={"title": title, "format": "normal", "limit": 20,
                                              "api_key": key},
                          headers={"Accept": "application/json"}, timeout=(3, 6), stream=True,
                          allow_redirects=False) as response:
            if response.status_code == 429:
                with _moby_lock:
                    scope.next_at = max(scope.next_at,
                        time.monotonic() + _moby_retry(response.headers.get("Retry-After", "")))
                note_provider_failure(FAILED_QUOTA)
                return GameInfo()
            if response.status_code != 200:
                note_provider_failure(FAILED_AUTH if response.status_code in (401, 403) else FAILED_NETWORK)
                return GameInfo()
            _bounded(response, output, MOBY_BYTES, time.monotonic() + 8)
        decoded = json.loads(output.getvalue())
        if not isinstance(decoded, dict) or not isinstance(decoded.get("games"), list):
            note_provider_failure()
            return GameInfo()
        info = _moby_pick(decoded["games"], wanted, names)
    except (requests.RequestException, ValueError, UnicodeError, OSError):
        # Network errors can contain the query URL including the API key.
        log.warning("MobyGames metadata lookup could not be completed")
        note_provider_failure()
        return GameInfo()
    with _moby_lock:
        scope.last_used = time.monotonic()
        _moby_cache[cache_key] = (scope.last_used + (scope.ttl() if info.found else MOBY_PREVIEW_TTL), info)
        _moby_cache.move_to_end(cache_key)
        if len(_moby_cache) > MOBY_CACHE_ITEMS:
            _moby_cache.popitem(last=False)
    return info


def _moby_pick(rows: list, wanted: str, names: set[str]) -> GameInfo:
    matches = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        title = _plain(row.get("title"), 300)
        if not title or _key(title) != wanted or not isinstance(row.get("platforms"), list):
            continue
        platforms = [p for p in row["platforms"] if isinstance(p, dict)
                     and _key(p.get("platform_name")) in names]
        if not platforms:
            continue
        source_url = _moby_link(row.get("moby_url"))
        if not source_url:
            identifier = row.get("game_id")
            if type(identifier) is int and 0 < identifier < 1_000_000_000:
                source_url = f"https://www.mobygames.com/game/{identifier}/"
        if not source_url:
            continue   # don't present MobyGames data without its direct credit link
        image = row.get("sample_cover")
        cover = ""
        if isinstance(image, dict):
            image_platforms = image.get("platforms")
            compatible = (isinstance(image_platforms, list)
                          and bool(names.intersection(_key(p) for p in image_platforms)))
            if compatible or (not image_platforms and len(row["platforms"]) == 1):
                cover = _moby_cover(image.get("image")) or _moby_cover(image.get("thumbnail_image"))
        genre_rows = row.get("genres") if isinstance(row.get("genres"), list) else []
        categories = tuple(x for row_genre in genre_rows[:40] if isinstance(row_genre, dict)
                           and row_genre.get("genre_category") == "Basic Genres"
                           and (x := _plain(row_genre.get("genre_name"), 100)))
        matches.append(GameInfo(title=title, summary=_plain(row.get("description")),
                                released=min(filter(None, (_date(p.get("first_release_date"))
                                                           for p in platforms)), default=""),
                                genres=categories, cover_url=cover, source="MobyGames",
                                source_url=source_url))
    return matches[0] if len(matches) == 1 else GameInfo()


PROVIDERS.update({
    "launchbox": {"label": "LaunchBox Games Database", "lookup": _launchbox,
                  "context": True, "fields": (), "ready": lambda cfg: True,
                  "offer": "no API key", "needs": "its local catalog is indexing",
                  "help": "No key. Enabling this provider downloads and indexes the official database in the background, at most weekly."},
    "mobygames": {"label": "MobyGames", "lookup": _moby, "context": True,
                  "fields": ("api_key",), "ready": lambda cfg: bool(cfg.get("api_key")),
                  "offer": "a MobyGames v2 API key", "needs": "its API key is empty",
                  "help": "Use your own MobyGames v2 API key in accordance with your plan. ROMarr applies a per-key cooldown."},
})
