"""Game libraries ROMarr can hand a finished ROM to.

ROMarr started against RomM and grew its assumptions: a `/api/roms` shape, a
RomM token, RomM's idea of a platform slug. That made "the *arr for games" true
only for people who had already chosen RomM.

This is the seam. A library is four questions -- is it up, how many games does
it hold, what are they, and please rescan -- and every backend answers those in
its own dialect. Adding one means implementing this protocol and nothing else;
the importer, the indexers and the UI never learn which is in use.

Three are implemented:

  * RomM      -- REST, /api/roms, bearer token from a username/password grant.
  * Gaseous   -- REST, /api/v1.1/Games. Listing is a POST with a mandatory
                 filter body, authenticated by session cookie rather than a
                 bearer token.
  * Retrom    -- grpc-web. Its REST surface fetches one game by id and has no
                 listing at all, so the protobuf wire format is spoken
                 directly.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import time
from collections import deque
from itertools import islice
from pathlib import Path, PurePosixPath, PureWindowsPath
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from .platforms import CARTRIDGE, resolve as resolve_platform
from .game_packages import BASE, read_head, wiiu_tmd_role
from .selection import (XBOX360_GAME_CONTENT, XBOX360_HEADER_SIZE,
                        is_xbox360_package_header, xbox360_package_is_game)

import requests

log = logging.getLogger(__name__)

# Short budget for anything a page waits on. A library that is merely slow must
# not read as ROMarr being broken.
HEALTH_TIMEOUT = 5


@dataclass(frozen=True)
class Game:
    """One game, reduced to what a poster grid and an import decision need."""

    id: str
    name: str
    platform: str = ""
    cover: str = ""
    # Which library server this came from. Empty when there is only one, so a
    # single-library install shows no redundant badge on every poster.
    source: str = ""
    # What the library server already knows about this game. Carried because
    # a shelf of 166,578 posters is unusable without axes to cut it on, and
    # asking the server again per filter would be a query per keystroke.
    #
    # Every one of these is optional and frequently absent: a library is
    # mostly UNIDENTIFIED until somebody runs a metadata scan, so the UI has
    # to treat "no genre" as the normal case rather than an error, and say
    # what share of the shelf it can actually filter.
    genres: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    year: int = 0
    rating: float = 0.0
    #: The release date in full, `YYYY-MM-DD`, when the server knows it.
    #: `year` alone cannot answer "what came out on this day", which is the
    #: only question a calendar is actually for -- and RomM carries the whole
    #: date, so throwing away the month and day was throwing away the page.
    #: Coarse for a real share of rows: a provider that only knows the year
    #: stores it as January 1st, so day counts are lumpy and the UI says so.
    released: str = ""
    #: When the library server first saw this row, and when it last changed
    #: it. RomM's `created_at`/`updated_at`, as `YYYY-MM-DD`. These are the
    #: dates a ROM library genuinely has a lot of -- every row carries them,
    #: where fewer than half carry a release date.
    added: str = ""
    updated: str = ""
    #: The rest of what the server already identified. Carried for the same
    #: reason genres are: Discover cuts the shelf on these, and asking the
    #: server per facet would be a query per click.
    franchises: tuple[str, ...] = ()
    companies: tuple[str, ...] = ()
    modes: tuple[str, ...] = ()
    #: How many people can play, as the provider phrases it ("1", "1-4").
    players: str = ""
    #: Where the bytes are. "local" is on disk here; a plugin-provided entry
    #: (Archive.org, Vimm's) is "cloud" -- the distinction people actually
    #: want to filter on, because one plays now and one has to be fetched.
    origin: str = "local"
    #: WHICH catalogue a "cloud" entry came from: "flashpoint", "archive", or
    #: "cloud" when it cannot be placed. One level finer than `origin`, and
    #: worth carrying separately because the two catalogues behave nothing
    #: alike -- a Flashpoint entry is a Ruffle target with no hash and no
    #: metadata, an Archive.org entry is a real dump somebody else is hosting.
    #: Always "local" when `origin` is, so the two never disagree.
    provenance: str = "local"
    #: The file's extension, lowercase and with the dot -- `.swf`, `.chd`.
    #:
    #: Carried because the platform does not decide which player can open a
    #: row and the extension mostly does: a `.swf` is Ruffle's, a `.zip` under
    #: `dos` is any of three players', a `.chd` under `arcade` is nobody's.
    #: RomM publishes it as `fs_extension` on every row, with no dot; the
    #: backends normalise it here so `playability.routes_for_file` gets one
    #: shape whichever server the row came from. Empty when the backend does
    #: not say, which is not the same as a file with no extension -- the
    #: player model treats both as "no extension to go on" and answers the
    #: platform question instead of pretending to answer the file one.
    extension: str = ""
    #: The library server's own slug for the platform, where `platform` is its
    #: display name.
    #:
    #: Both, because they are not interchangeable and the display name is the
    #: one that misleads. Resolving RomM's display names rather than its slugs
    #: sends "Nintendo Switch" to `nes`, "PlayStation Vita" to `psx` and
    #: "Turbografx-16/PC Engine CD" to the *cartridge* TurboGrafx -- 4,185
    #: rows answered about the wrong machine on the library this was measured
    #: against, and the last of those is the kind of wrong that looks right.
    #: The slug is unambiguous, so anything asking "what plays this" uses it
    #: and falls back to the display name only when a backend has no slug.
    platform_slug: str = ""
    file_name: str = ""
    local_path: str = ""
    #: Stable configured library ID. The display name can change or be shared.
    library_id: str = ""
    languages: tuple[str, ...] = ()
    size_bytes: int | None = None
    #: The game's own folder when the game is a folder rather than one file
    #: (multi-disc sets, Xbox 360 GoD/XBLA/XEX layouts), else "". A launch
    #: file such as `default.xex` or a hex package header names nothing, so
    #: media and gamelist entries are keyed on this folder instead.
    folder: str = ""
    #: Optional display label for a file-named row. The original name stays
    #: the annotation, title matching and compatibility key.
    identified_title: str = ""


# Budget for the background shelf fetch. Nothing waits on it, so it is
# generous: RomM's library query takes around three minutes on a large,
# contended library, and a short budget could never succeed.
#
# It belongs here rather than on one backend. It was defined only on Romm, and
# the service reads it off whichever library is attached -- so Gaseous and
# Retrom raised AttributeError on every refresh, which _refresh_counts catches
# and logs as a bare class name. The Library page stayed empty forever with
# nothing to go on.
DEFAULT_BACKGROUND_TIMEOUT = 300


# ------------------------------------------------------------- provenance --
#
# "Cloud" was one bucket and it should never have been. A large library's
# catalogued half is two entirely different things wearing the same badge, and
# the operator's own question -- "where are my Archive.org games, where are my
# Flashpoint games" -- cannot be answered while they are added together.
#
# There is no field on a RomM row that says which. It was looked for: RomM 5.1
# carries `flashpoint_id` and `flashpoint_metadata` columns and they are null
# and empty on all 94,415 catalogued rows of the library this was measured
# against; both catalogues land on the same platform (`browser`), in the same
# `fs_path` (`roms/flash`), with no cover, no hash and no metadata. The
# filename is the only thing that differs -- and it differs reliably, because
# ROMarr's own indexers are what wrote it.

#: Flashpoint's launcher names every GameZip `<guid>-<ms>.zip`, and
#: `build_fp_index.py` keeps the first eight hex of that guid as the suffix on
#: the name RomM ends up serving: `<title>__<8 hex>.swf`.
#:
#: Measured against the 141,055 Flashpoint and 22,720 Archive.org names ROMarr
#: had indexed for that library: it caught 141,055 of 141,055 Flashpoint names
#: and mislabelled 18 Archive.org ones -- items whose own filename happens to
#: end in eight hex digits. 99.98% agreement over 94,415 live rows.
_FLASHPOINT_ID = re.compile(r"__[0-9a-f]{8}\.[A-Za-z0-9]+$")

#: An Archive.org entry is `<item identifier>__<file inside the item>`, which
#: is what `build_index.py` writes. Deliberately weaker than the Flashpoint
#: rule -- it recognises a shape, not an identifier -- so it is consulted only
#: after Flashpoint has had its say and only for entries the library server has
#: already told us are not on disk.
_ARCHIVE_MEMBER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()-]*__[A-Za-z0-9._ ()-]+$")


def classify_provenance(name: str, origin: str = "local") -> str:
    """Which catalogue a shelf entry came from.

    One of "local", "flashpoint", "archive" or "cloud". `origin` decides the
    first of those and nothing overrides it: a file on disk is local whatever
    it is called, because the library server counted the bytes and that beats
    any guess made from a filename.

    Everything else is a guess, and the point of the last bucket is that it
    stays a guess. An entry that matches neither pattern is reported as plain
    "cloud" rather than assigned to whichever catalogue is larger -- the
    numbers on this page exist because somebody could not trust the ones that
    came before them, and inventing a source to make a breakdown add up
    tidily is exactly how that happened.
    """
    if str(origin or "local").lower() != "cloud":
        return "local"
    text = str(name or "")
    if _FLASHPOINT_ID.search(text):
        return "flashpoint"
    if _ARCHIVE_MEMBER.match(text):
        return "archive"
    return "cloud"


def library_counts(backend) -> dict:
    """`{"total", "on_disk", "catalogued"}` from whichever a backend can answer.

    `count()` is the whole protocol here, and on a library that catalogues
    entries it does not hold, it answers with the two categories added
    together. That is how one number came to mean "72,120 files you have" and
    "94,428 things you would have to fetch" at the same time, on the nav badge
    and on the Stats page, with nothing anywhere saying which.

    A backend that can separate them implements `counts()`. One that cannot
    reports everything as on disk, which is not a shrug: the other backends
    index files they actually hold, so for them the two numbers really are the
    same one. `on_disk` comes back None only when a backend tried to split and
    could not trust the answer -- see Romm.counts.
    """
    split = getattr(backend, "counts", None)
    if callable(split):
        got = split()
        if isinstance(got, dict) and "total" in got:
            return got
    total = int(backend.count())
    return {"total": total, "on_disk": total, "catalogued": 0}


def library_fingerprint(backend):
    """A cheap value that changes when a library's contents do, or None.

    None means the backend cannot tell, and the caller reads it in full. A
    server without a dedicated signal falls back to its counts, which see
    additions and removals; edits wait for the periodic full read.
    """
    mark = getattr(backend, "fingerprint", None)
    if callable(mark):
        return mark()
    if callable(getattr(backend, "iter_games", None)):
        return None
    return tuple(sorted(library_counts(backend).items()))


@runtime_checkable
class Library(Protocol):
    """What ROMarr needs from a game library, and nothing more.

    `counts()` is deliberately absent from this list even though the service
    calls it. It is an optional refinement of `count()`, reached through
    `library_counts` above, and requiring it here would make every existing
    backend -- including out-of-tree drivers -- stop satisfying an isinstance
    check they satisfied yesterday.
    """

    name: str

    # Every backend carries this, so the service can ask any of them for a
    # slow background read without knowing which one it has.
    BACKGROUND_TIMEOUT: int

    @property
    def configured(self) -> bool: ...

    def reachable(self) -> bool: ...

    def count(self) -> int: ...

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[Game]: ...

    def rescan(self, platform_slug: str | None = None) -> bool: ...


def _absolute(base: str, url: str) -> str:
    """Make a cover URL absolute, since backends return both forms."""
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    return f"{base.rstrip('/')}/{url.lstrip('/')}"


# ------------------------------------------------------------------ Gaseous --

@dataclass(frozen=True)
class GaseousConfig:
    base_url: str
    api_key: str = ""
    username: str = ""
    password: str = ""
    timeout: int = 30


class GaseousLibrary:
    """gaseous-server: https://github.com/gaseous-project/gaseous-server

    Three things about its API are worth stating, because all three were only
    discovered by running one:

      * Listing games is a POST with a JSON body, not a query string. A GET
        returns a redirect to the login page, which reads as a wrong path
        rather than a wrong method.
      * It authenticates with a session cookie, not a bearer token. An
        unauthenticated call does not return 401 -- it 302s to
        /Identity/Account/Login, which then 404s under /api, so the failure
        arrives looking like a missing endpoint.
      * The filter body is not optional. Name, Genre, Theme, GameMode,
        Platform and PlayerPerspective are all required even when empty, and
        omitting them is a 400 listing every one of them.
    """

    name = "Gaseous"
    BACKGROUND_TIMEOUT = DEFAULT_BACKGROUND_TIMEOUT

    def __init__(self, config: GaseousConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()
        self._logged_in = False

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _url(self, path: str) -> str:
        return f"{self._config.base_url.rstrip('/')}/api/v1.1/{path.lstrip('/')}"

    def _headers(self) -> dict[str, str]:
        # An API key is honoured if one is configured, but Gaseous itself
        # issues session cookies, so this is the exception rather than the
        # rule.
        if self._config.api_key:
            return {"Authorization": f"Bearer {self._config.api_key}"}
        return {}

    def _login(self) -> bool:
        """Establish a session, once, if credentials were supplied.

        The cookie lives on the requests.Session, so every later call carries
        it without any explicit token handling.
        """
        if self._logged_in or not self._config.username:
            return self._logged_in
        try:
            r = self._session.post(
                self._url("Account/Login"),
                json={
                    "Email": self._config.username,
                    "Password": self._config.password,
                    "RememberMe": True,
                },
                timeout=self._config.timeout,
            )
        except requests.RequestException as err:
            log.warning("gaseous login failed: %s", err.__class__.__name__)
            return False
        if not r.ok:
            # Never echo the body: a failed auth response can repeat the
            # submitted credentials back at you.
            log.warning("gaseous login rejected with status %s", r.status_code)
            return False
        self._logged_in = True
        return True

    def reachable(self) -> bool:
        try:
            r = self._session.get(self._url("HealthCheck"), headers=self._headers(),
                                  timeout=HEALTH_TIMEOUT)
            return r.ok
        except requests.RequestException as err:
            log.warning("gaseous unreachable: %s", err.__class__.__name__)
            return False

    # Every field here is required by the server even when empty. Kept as one
    # constant so the requirement is stated once rather than repeated.
    _EMPTY_FILTER = {
        "Name": "",
        "Genre": [],
        "Theme": [],
        "GameMode": [],
        "Platform": [],
        "PlayerPerspective": [],
    }

    def _search(self, limit: int, offset: int, timeout: int | None):
        self._login()
        body = dict(self._EMPTY_FILTER)
        body.update({
            "pageNumber": (offset // max(limit, 1)) + 1,
            "pageSize": limit,
        })
        r = self._session.post(self._url("Games"), json=body, headers=self._headers(),
                               timeout=timeout or self._config.timeout)
        r.raise_for_status()
        return r.json()

    def count(self) -> int:
        payload = self._search(limit=1, offset=0, timeout=HEALTH_TIMEOUT)
        if isinstance(payload, dict):
            for key in ("count", "totalCount", "total"):
                if isinstance(payload.get(key), int):
                    return payload[key]
            return len(payload.get("games") or payload.get("items") or [])
        return len(payload or [])

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[Game]:
        payload = self._search(limit, offset, timeout)
        rows = payload if isinstance(payload, list) else (
            payload.get("games") or payload.get("items") or []
        )
        base = self._config.base_url
        out: list[Game] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            gid = str(row.get("id") or row.get("metadataMapId") or "")
            if not gid:
                continue
            out.append(Game(
                id=gid,
                name=str(row.get("name") or row.get("nameThe") or "Unknown"),
                platform=str(row.get("platformName") or row.get("platform") or ""),
                # Cover art is served from the game id rather than a path in
                # the payload.
                cover=_absolute(base, f"/api/v1.1/Games/{gid}/cover/image"),
            ))
        return out

    def rescan(self, platform_slug: str | None = None) -> bool:
        """Nothing to ask. Gaseous has no scan trigger, so this is a no-op.

        It used to POST ContentManager/Rescan, which does not exist -- every
        import logged a 404 for a call that was never going to work. Enumerated
        from the server's own OpenAPI documents: 89 paths under /api/v1 and 93
        under /api/v1.1, and not one of them starts a scan. Gaseous picks up
        files only on its own schedule, via two background tasks:

          * TitleIngestor, every 1 minute, which processes whatever is in
            Gaseous's *Import* directory.
          * LibraryScan, every 1440 minutes -- once a day -- which walks the
            configured library paths.

        So a ROM filed into a Gaseous library path can take up to a day to
        appear, and that is a property of Gaseous rather than something ROMarr
        can fix from out here. Two ways to make it prompt, both in the README:
        point this library's path at Gaseous's Import directory, or lower
        LibraryScan's interval in Gaseous itself.

        Returns True because there is nothing to do and nothing failed. A False
        here would mark every successful import as partly broken over a call
        that does not exist.
        """
        return True


# ------------------------------------------------------------------- Retrom --

@dataclass(frozen=True)
class RetromConfig:
    base_url: str
    api_key: str = ""
    timeout: int = 30


class RetromLibrary:
    """retrom: https://github.com/jmberesford/retrom

    Retrom's REST surface fetches a single game by id and nothing else -- there
    is no list endpoint there at all. Listing is a gRPC call, exposed over
    grpc-web on the same port, so that is what this speaks.

    Rather than pull in protobuf tooling for two messages, the wire format is
    written and read directly. It is small and stable, and the alternative is a
    code-generation step in a project that otherwise has none.
    """

    name = "Retrom"
    BACKGROUND_TIMEOUT = DEFAULT_BACKGROUND_TIMEOUT

    # From packages/codegen/protos. Field numbers are part of the contract and
    # can only change in a breaking release, so pinning them is as safe as a
    # generated stub and far less machinery.
    _F_GAMES, _F_METADATA = 1, 2                              # GetGamesResponse
    _F_GAME_ID, _F_GAME_PATH, _F_GAME_PLATFORM = 1, 3, 4      # Game
    _F_META_GAME_ID, _F_META_NAME, _F_META_COVER = 1, 2, 4    # GameMetadata

    def __init__(self, config: RetromConfig, session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self._config.base_url)

    def _rpc(self, method: str, body: bytes, timeout: int | None) -> bytes:
        """One grpc-web call, returning the raw framed response."""
        url = f"{self._config.base_url.rstrip('/')}/retrom.{method}"
        headers = {"content-type": "application/grpc-web+proto"}
        if self._config.api_key:
            headers["authorization"] = f"Bearer {self._config.api_key}"
        # grpc-web frames a message as one flag byte, four big-endian length
        # bytes, then the payload.
        framed = b"\x00" + len(body).to_bytes(4, "big") + body
        r = self._session.post(url, data=framed, headers=headers,
                               timeout=timeout or self._config.timeout)
        r.raise_for_status()
        return r.content

    @staticmethod
    def _frames(raw: bytes):
        """Yield message payloads, skipping the trailer.

        The final frame sets the high bit in its flag byte and carries trailing
        headers rather than a message; decoding it as protobuf yields nonsense.
        """
        i = 0
        while i + 5 <= len(raw):
            flag = raw[i]
            length = int.from_bytes(raw[i + 1:i + 5], "big")
            payload = raw[i + 5:i + 5 + length]
            i += 5 + length
            if flag & 0x80:
                continue
            yield payload

    @staticmethod
    def _varint(buf: bytes, i: int) -> tuple[int, int]:
        value = shift = 0
        while i < len(buf):
            byte = buf[i]
            i += 1
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        return value, i

    @staticmethod
    def _fields(buf: bytes):
        """Walk a protobuf message, yielding (field_number, value).

        Handles the wire types these messages actually use: varint for numbers
        and length-delimited for strings and nested messages. Fixed-width types
        are skipped rather than misread.
        """
        i = 0
        while i < len(buf):
            tag, i = RetromLibrary._varint(buf, i)
            if tag == 0:
                break
            field, wire = tag >> 3, tag & 7
            if wire == 0:
                value, i = RetromLibrary._varint(buf, i)
                yield field, value
            elif wire == 2:
                length, i = RetromLibrary._varint(buf, i)
                yield field, buf[i:i + length]
                i += length
            elif wire == 5:
                i += 4
            elif wire == 1:
                i += 8
            else:
                break

    def _get_games(self, timeout: int | None) -> list[Game]:
        # with_metadata is field 3, a varint set to true. Without it the
        # response carries paths but no names, and every tile reads as a
        # filename.
        body = bytes([(3 << 3) | 0, 1])
        raw = self._rpc("GameService/GetGames", body, timeout)

        paths: dict[int, str] = {}
        platforms: dict[int, str] = {}
        names: dict[int, str] = {}
        covers: dict[int, str] = {}

        for payload in self._frames(raw):
            for field, value in self._fields(payload):
                if field == self._F_GAMES and isinstance(value, bytes):
                    gid, path, platform = 0, "", ""
                    for f, v in self._fields(value):
                        if f == self._F_GAME_ID and isinstance(v, int):
                            gid = v
                        elif f == self._F_GAME_PATH and isinstance(v, bytes):
                            path = v.decode("utf-8", "replace")
                        elif f == self._F_GAME_PLATFORM and isinstance(v, int):
                            platform = str(v)
                    if gid:
                        paths[gid] = path
                        platforms[gid] = platform
                elif field == self._F_METADATA and isinstance(value, bytes):
                    gid, name, cover = 0, "", ""
                    for f, v in self._fields(value):
                        if f == self._F_META_GAME_ID and isinstance(v, int):
                            gid = v
                        elif f == self._F_META_NAME and isinstance(v, bytes):
                            name = v.decode("utf-8", "replace")
                        elif f == self._F_META_COVER and isinstance(v, bytes):
                            cover = v.decode("utf-8", "replace")
                    if gid:
                        names[gid] = name
                        covers[gid] = cover

        out: list[Game] = []
        for gid, path in paths.items():
            name = names.get(gid) or ""
            if not name:
                # Without metadata, show the filename rather than somebody's
                # entire filesystem path.
                name = path.replace("\\", "/").rstrip("/").split("/")[-1] or str(gid)
            out.append(Game(
                id=str(gid),
                name=name,
                platform=platforms.get(gid, ""),
                cover=_absolute(self._config.base_url, covers.get(gid, "")),
            ))
        return out

    def reachable(self) -> bool:
        try:
            # The service redirects / to its web UI, which is a cheap and
            # honest liveness check.
            r = self._session.get(f"{self._config.base_url.rstrip('/')}/",
                                  timeout=HEALTH_TIMEOUT, allow_redirects=False)
            return r.status_code < 500
        except requests.RequestException as err:
            log.warning("retrom unreachable: %s", err.__class__.__name__)
            return False

    def count(self) -> int:
        return len(self._get_games(HEALTH_TIMEOUT))

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[Game]:
        # GetGames has no paging of its own, so the window is applied here.
        return self._get_games(timeout)[offset:offset + limit]

    def rescan(self, platform_slug: str | None = None) -> bool:
        try:
            self._rpc("LibraryService/UpdateLibrary", b"", self._config.timeout)
            return True
        except requests.RequestException as err:
            log.warning("retrom rescan failed: %s", err)
            return False


# ----------------------------------------------------------------- registry --

# What an operator may put in LIBRARY_KIND. Unknown values are refused rather
# than defaulting: silently importing into the wrong library, or into none at
# all, is worse than starting with a clear error.
LIBRARY_KINDS = ("romm", "gaseous", "retrom", "jellyemu", "folder")


def lite_install(env) -> bool:
    """Whether the operator selected the opt-in Lite profile."""
    return str(env.get("ROMARR_INSTALL_PROFILE") or "").strip().lower() == "lite"


def initial_library_kind(env) -> str:
    """Resolve the environment's first library before stored settings load."""
    return (env.get("LIBRARY_KIND") or ("folder" if lite_install(env) else "romm")).strip().lower()




# ------------------------------------------------------ Jellyfin / JellyEmu --

_JELLYEMU_PLATFORM_ALIASES: dict[str, str] = {
    "nes": "nes", "famicom": "nes", "fds": "nes",
    "snes": "snes", "super nintendo": "snes", "super famicom": "snes",
    "n64": "n64", "nintendo 64": "n64", "64dd": "n64",
    "gb": "gb", "game boy": "gb", "gameboy": "gb",
    "gbc": "gbc", "game boy color": "gbc", "gameboy color": "gbc",
    "gba": "gba", "game boy advance": "gba",
    "nds": "nds", "nintendo ds": "nds", "3ds": "3ds", "nintendo 3ds": "3ds",
    "gc": "ngc", "gamecube": "ngc", "ngc": "ngc",
    "wii": "wii", "wiiu": "wiiu", "wii u": "wiiu",
    "switch": "switch", "nintendo switch": "switch",
    "ps1": "psx", "psx": "psx", "playstation": "psx",
    "ps2": "ps2", "playstation 2": "ps2",
    "ps3": "ps3", "playstation 3": "ps3",
    "psp": "psp", "playstation portable": "psp",
    "vita": "psvita", "psvita": "psvita", "ps vita": "psvita",
    "genesis": "genesis", "megadrive": "genesis", "mega drive": "genesis", "md": "genesis",
    "sms": "sms", "master system": "sms", "game gear": "gamegear", "gg": "gamegear",
    "saturn": "saturn", "sega saturn": "saturn",
    "dreamcast": "dc", "dc": "dc", "sega dreamcast": "dc",
    "arcade": "arcade", "mame": "arcade", "fbneo": "arcade", "neogeo": "neogeo",
    "pce": "tg16", "pc engine": "tg16", "turbografx": "tg16", "tg16": "tg16",
    "atari 2600": "atari2600", "atari2600": "atari2600",
    "dos": "dos", "ms-dos": "dos", "pico-8": "pico8", "pico8": "pico8", "flash": "flash",
}

def jellyfin_auth_headers(token: str) -> dict[str, str]:
    """Build Jellyfin's modern API-key header without permitting delimiters."""
    if not token:
        return {}
    if not re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,512}', token):
        raise ValueError("Invalid Jellyfin API key format")
    return {"Authorization": f'MediaBrowser Client="ROMarr", Device="Server", '
                             f'DeviceId="romarr-library", Version="1.0", Token="{token}"'}


def preserve_jellyfin_auth(request):
    """Keep explicit authorization from being replaced by an ambient netrc entry."""
    return request


@dataclass(frozen=True)
class JellyEmuConfig:
    base_url: str
    api_key: str = ""
    library_id: str = ""
    public_url: str = ""
    timeout: int = 30


class JellyEmuLibrary:
    """Jellyfin + JellyEmu game library over Jellyfin's REST API.

    Connects with a Jellyfin API key in the MediaBrowser Authorization header, optionally
    scoped to a specific Jellyfin library (`library_id` / `ParentId`). JellyEmu
    registers ROMs as Jellyfin Books tagged `JellyEmu`.
    Deep-links directly to JellyEmu's in-browser player (`/jellyemu/play/{id}`)
    and triggers Jellyfin library scans (`POST /Library/Refresh` or targeted
    `POST /Items/{library_id}/Refresh`) after ROMarr imports a new game.
    """

    name = "Jellyfin / JellyEmu"
    BACKGROUND_TIMEOUT = 120

    def __init__(self, config: JellyEmuConfig, session: requests.Session | None = None):
        self.cfg = config
        self.base = (config.base_url or "").rstrip("/")
        self.public_base = (config.public_url or config.base_url or "").rstrip("/")
        self.s = session or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self.base and self.cfg.api_key)

    def _headers(self) -> dict[str, str]:
        return jellyfin_auth_headers(self.cfg.api_key)

    def _get(self, path: str, *, params: dict | None = None,
             timeout: int | None = None) -> dict | list:
        r = self.s.get(
            f"{self.base}{path}",
            params=params,
            headers=self._headers(),
            timeout=timeout or self.cfg.timeout,
            auth=preserve_jellyfin_auth,
            allow_redirects=False,
        )
        if 300 <= r.status_code < 400:
            raise requests.HTTPError("Use Jellyfin's final server URL, without a redirect")
        r.raise_for_status()
        return r.json()

    def detect_plugin(self, *, timeout: int = HEALTH_TIMEOUT) -> dict | None:
        """Return JellyEmu plugin metadata from Jellyfin `/Plugins` when installed."""
        if not self.configured:
            return None
        try:
            plugins = self._get("/Plugins", timeout=timeout)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(plugins, list):
            return None
        for p in plugins:
            if isinstance(p, dict) and "jellyemu" in str(p.get("Name") or "").lower():
                return {
                    "name": str(p.get("Name") or "JellyEmu"),
                    "version": str(p.get("Version") or ""),
                    "status": str(p.get("Status") or ""),
                }
        return None

    def reachable(self) -> bool:
        if not self.configured:
            return False
        try:
            info = self._get("/System/Info", timeout=HEALTH_TIMEOUT)
            return isinstance(info, dict) and bool(info.get("ServerName") or info.get("Version") or info.get("Id"))
        except Exception:  # noqa: BLE001
            return False

    def _items_params(self, *, limit: int, offset: int, count_only: bool = False) -> dict[str, str | int]:
        params: dict[str, str | int] = {
            "Recursive": "true",
            "StartIndex": max(0, int(offset)),
            "Limit": max(0, int(limit)),
            "IncludeItemTypes": "Book",
            "Tags": "JellyEmu",
            "EnableTotalRecordCount": "true" if count_only else "false",
        }
        if count_only:
            params.update({"EnableImages": "false", "EnableUserData": "false"})
        else:
            # PremiereDate, ProductionYear and CommunityRating are ordinary DTO
            # fields, not valid Jellyfin ItemFields query values.
            params["Fields"] = "Path,Genres,DateCreated,Studios,Tags"
        if self.cfg.library_id:
            params["ParentId"] = self.cfg.library_id
        return params

    def count(self) -> int:
        if not self.configured:
            return 0
        try:
            # Limit the returned records even on servers that treat zero as
            # unlimited; TotalRecordCount describes the full filtered query.
            data = self._get("/Items", params=self._items_params(limit=1, offset=0, count_only=True),
                             timeout=HEALTH_TIMEOUT)
            if isinstance(data, dict):
                return int(data.get("TotalRecordCount") or 0)
        except Exception:  # noqa: BLE001
            return 0
        return 0

    def play_url(self, item_id: str) -> str:
        """Deep-link directly into JellyEmu's browser player for this item."""
        clean = str(item_id or "").strip()
        if not clean or not self.public_base:
            return ""
        return f"{self.public_base}/jellyemu/play/{clean}"

    @staticmethod
    def _item_path(raw_path: str) -> PurePosixPath | PureWindowsPath:
        # Jellyfin may run on Windows even when ROMarr runs in Linux.
        return PureWindowsPath(raw_path) if "\\" in raw_path else PurePosixPath(raw_path)

    @staticmethod
    def _resolve_item_platform(item: dict) -> str:
        raw_path = str(item.get("Path") or "")
        tags = item.get("Tags") if isinstance(item.get("Tags"), list) else []
        candidates: list[str] = []
        for t in tags:
            s = str(t or "").strip()
            if s:
                candidates.append(s)
        if raw_path:
            p = JellyEmuLibrary._item_path(raw_path)
            for parent in (p.parent.name, p.parent.parent.name):
                if parent:
                    candidates.append(parent)
        for cand in candidates:
            low = cand.lower()
            if low in _JELLYEMU_PLATFORM_ALIASES:
                return _JELLYEMU_PLATFORM_ALIASES[low]
            resolved = resolve_platform(cand)
            if resolved:
                return resolved.slug
        return ""

    @staticmethod
    def _is_game_item(item: dict) -> bool:
        if not isinstance(item, dict) or item.get("IsFolder"):
            return False
        tags = item.get("Tags")
        return (
            str(item.get("Type") or "").casefold() == "book"
            and isinstance(tags, list)
            and any(isinstance(tag, str) and tag.casefold() == "jellyemu" for tag in tags)
        )

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[Game]:
        if not self.configured:
            return []
        data = self._get("/Items", params=self._items_params(limit=limit, offset=offset),
                         timeout=timeout or self.cfg.timeout)
        rows = data.get("Items") if isinstance(data, dict) else []
        if not isinstance(rows, list):
            return []
        out: list[Game] = []
        for item in rows:
            if not self._is_game_item(item):
                continue
            item_id = str(item.get("Id") or "").strip()
            name = str(item.get("Name") or "").strip()
            if not item_id or not name:
                continue
            raw_path = str(item.get("Path") or "")
            img_tags = item.get("ImageTags") if isinstance(item.get("ImageTags"), dict) else {}
            cover = (
                f"{self.public_base}/Items/{item_id}/Images/Primary"
                if img_tags.get("Primary") and self.public_base
                else ""
            )
            genres = tuple(str(g) for g in (item.get("Genres") or []) if g)
            studios = tuple(
                str(s.get("Name")) for s in (item.get("Studios") or [])
                if isinstance(s, dict) and s.get("Name")
            )
            year = int(item.get("ProductionYear") or 0)
            rating = float(item.get("CommunityRating") or 0.0)
            released = str(item.get("PremiereDate") or "")[:10]
            added = str(item.get("DateCreated") or "")[:10]
            out.append(Game(
                id=item_id,
                name=name,
                platform=self._resolve_item_platform(item),
                cover=cover,
                genres=genres,
                year=year,
                rating=rating,
                released=released,
                added=added,
                companies=studios,
                file_name=self._item_path(raw_path).name if raw_path else "",
            ))
        return out

    def rescan(self, platform_slug: str | None = None) -> bool:
        if not self.configured:
            return False
        try:
            if self.cfg.library_id:
                r = self.s.post(
                    f"{self.base}/Items/{self.cfg.library_id}/Refresh",
                    params={"Recursive": "true", "MetadataRefreshMode": "Default"},
                    headers=self._headers(),
                    auth=preserve_jellyfin_auth,
                    allow_redirects=False,
                    timeout=HEALTH_TIMEOUT,
                )
            else:
                r = self.s.post(
                    f"{self.base}/Library/Refresh",
                    headers=self._headers(),
                    auth=preserve_jellyfin_auth,
                    allow_redirects=False,
                    timeout=HEALTH_TIMEOUT,
                )
            return r.status_code in (200, 202, 204)
        except Exception:  # noqa: BLE001
            return False


def library_environment_profile(kind: str, env: dict[str, str]) -> dict[str, str]:
    """Resolve configured credentials for the initial backend without mixing origins."""
    primary = str(env.get("LIBRARY_URL") or "").strip()
    legacy = str(env.get("ROMM_URL") or "").strip() if kind == "romm" else ""
    primary_origin = library_credential_origin(primary)
    legacy_origin = library_credential_origin(legacy)
    # An explicitly malformed primary is a configuration error, never a
    # request to fall back to another destination.
    url = (primary if primary_origin is not None else "") if primary else (
        legacy if legacy_origin is not None else "")
    destination = primary_origin if primary else legacy_origin
    allow_generic = destination is not None and destination == primary_origin
    allow_legacy = destination is not None and destination == legacy_origin

    def value(generic: str, old: str) -> str:
        return ((env.get(generic) or "") if allow_generic else "") or (
            (env.get(old) or "") if allow_legacy else "")

    return {
        "url": url,
        "username": "" if kind == "jellyemu" else value("LIBRARY_USERNAME", "ROMM_USERNAME"),
        "password": "" if kind == "jellyemu" else value("LIBRARY_PASSWORD", "ROMM_PASSWORD"),
        "api_key": value("LIBRARY_API_KEY", "ROMM_API_TOKEN"),
    }


def build_library(kind: str, env: dict[str, str]):
    """Construct the configured library backend.

    Reads the same generic variables for every backend -- LIBRARY_URL and
    friends. The original ROMM_* names still work for RomM when ROMM_URL
    identifies the matching origin.
    """
    from .clients import Romm, RommConfig  # local import: avoids a cycle

    kind = (kind or "romm").strip().lower()
    if kind not in LIBRARY_KINDS:
        raise ValueError(
            f"unknown library kind {kind!r}; expected one of {', '.join(LIBRARY_KINDS)}"
        )

    profile = library_environment_profile(kind, env)
    url, key = profile["url"], profile["api_key"]
    user, pw = profile["username"], profile["password"]

    if kind == "gaseous":
        return GaseousLibrary(GaseousConfig(base_url=url, api_key=key,
                                            username=user, password=pw))
    if kind == "retrom":
        return RetromLibrary(RetromConfig(base_url=url, api_key=key))
    if kind == "jellyemu":
        return JellyEmuLibrary(JellyEmuConfig(
            base_url=url,
            api_key=key,
            library_id=env.get("JELLYFIN_LIBRARY_ID") or env.get("LIBRARY_ID", ""),
            public_url=env.get("LIBRARY_PUBLIC_URL", ""),
        ))
    if kind == "folder":
        # No server, so the path is the whole configuration.
        return FolderLibrary(FolderConfig(
            root=env.get("LIBRARY_PATH") or env.get("ROMM_LIBRARY", "")))
    return Romm(RommConfig(base_url=url, username=user, password=pw, api_token=key))


# -------------------------------------------------------------------- Folder --

@dataclass(frozen=True)
class FolderConfig:
    root: str
    platform_folders: dict[str, str] = field(default_factory=dict)


class FolderScanError(OSError):
    """A read that yielded usable games but encountered unreadable entries."""

    def __init__(self, failures):
        """Retain error classes only, never private paths or exception messages."""
        self.folder_failures = tuple(failures)
        super().__init__(f"Library read incomplete: {len(self.folder_failures)} filesystem errors")


ROM_ARCHIVES = (".zip", ".7z", ".rar")


def rom_file_extensions(archives: tuple[str, ...] = ROM_ARCHIVES) -> set[str]:
    """File suffixes supported by folder libraries and launcher exports."""
    from .platforms import PLATFORMS
    return {ext for platform in PLATFORMS for ext in platform.extensions} | set(archives)


class FolderLibrary:
    """A directory, which is what most of the emulation world actually uses.

    RomM, Gaseous and Retrom are servers with APIs. Almost everything else is
    not: Batocera, RetroPie, Recalbox, EmulationStation and ES-DE, EmuDeck,
    Pegasus, Lakka, muOS, ArkOS, LaunchBox, Playnite and Steam ROM Manager all
    read ROMs from a folder laid out by platform. Supporting "a folder" supports
    every one of them at once, and it is also the honest answer for somebody who
    just wants the file in the right place.

    There is no server to talk to, so three of the four questions are answered
    from the filesystem and the fourth is a no-op: nothing needs telling, the
    frontend picks the file up the next time it scans. That is not a limitation
    being papered over -- it is what those frontends do.
    """

    name = "Folder"
    BACKGROUND_TIMEOUT = DEFAULT_BACKGROUND_TIMEOUT
    ARCHIVES = ROM_ARCHIVES

    # Walking a library of tens of thousands of files on every refresh is not
    # worth it for a number on a badge, so the walk stops here and the count is
    # reported as at-least. An honest ceiling beats a slow exact answer.
    MAX_SCAN = 50_000

    def __init__(self, config: FolderConfig):
        self._config = config
        reverse: dict[str, str] = {}
        for slug, folder in (config.platform_folders or {}).items():
            clean_slug = str(slug or "").strip().lower()
            clean_folder = str(folder or "").strip().replace("\\", "/").strip("/")
            if clean_slug and clean_folder:
                reverse[clean_folder.casefold()] = clean_slug
                # Also match the leaf segment when the override includes a leading 'roms/'.
                if clean_folder.lower().startswith("roms/"):
                    reverse[clean_folder[5:].casefold()] = clean_slug
        self._folder_to_slug = reverse

    def _resolve_folder_platform(self, folder: str) -> str:
        """Map a folder name to its canonical platform slug using platform_folders overrides (#387)."""
        clean = str(folder or "").strip()
        if not clean:
            return ""
        mapped = self._folder_to_slug.get(clean.casefold())
        if mapped:
            return mapped
        return clean

    @property
    def configured(self) -> bool:
        return bool(self._config.root)

    @property
    def _root(self):
        from pathlib import Path
        return Path(self._config.root)

    def _extensions(self) -> set[str]:
        return rom_file_extensions(self.ARCHIVES)

    @staticmethod
    def _fs_call(operation):
        """Retry temporary nonblocking filesystem failures with a small budget."""
        for attempt in range(3):
            try:
                return operation()
            except BlockingIOError:
                if attempt == 2:
                    raise
                time.sleep((0.05, 0.15)[attempt])

    @staticmethod
    def _directory_entries(directory):
        """Stream one directory, resuming without duplicates after a busy share."""
        seen = set()
        for attempt in range(3):
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if entry.name not in seen:
                            seen.add(entry.name)
                            yield entry
                return
            except BlockingIOError:
                if attempt == 2:
                    raise
                time.sleep((0.05, 0.15)[attempt])

    # Folders under `Contents/` that hold an emulator's own storage rather than
    # games. A Switch release that bundles Yuzu or Ryujinx carries its NAND, and
    # every file in `Contents/registered` is an .nca named by a content id --
    # read as games they surface as hash titles under platforms called `00000000`.
    NAND_CONTENT_DIRS = frozenset({"registered", "placehld"})

    @classmethod
    def _skipped_dir(cls, name: str, parent) -> bool:
        """Hidden folders (ROMarr's own collection spool among them) and NAND stores."""
        return name.startswith(".") or (name.lower() in cls.NAND_CONTENT_DIRS
                                        and parent.name.lower() == "contents")

    @staticmethod
    def _under_platforms(folders: tuple[str, ...]) -> tuple[str, ...]:
        """Folders from the platform down.

        RomM's two layouts put a `roms` folder above or below the platform:
        `roms/<platform>/<game>` and `<platform>/roms/<game>`. Either one is a
        container, dropped when it is not itself the platform.
        """
        if len(folders) > 1 and folders[0] == "roms":
            folders = folders[1:]
        if len(folders) > 1 and folders[1] == "roms":
            folders = folders[:1] + folders[2:]
        return folders

    @classmethod
    def _platform_of(cls, parts: tuple[str, ...]) -> str:
        """The platform folder under the root, however deep the file sits.

        `snes/Game.smc` and `switch/Game/update/Game.nsp` are snes and switch,
        not Game and update.
        """
        folders = cls._under_platforms(parts[:-1])
        return folders[0] if folders else ""

    @classmethod
    def _is_game_dir(cls, folders: tuple[str, ...]) -> bool:
        """Whether a folder, given relative to the root, holds one game.

        A folder directly inside a platform folder is a game, the way RomM
        reads `roms/<platform>/<game>/`: a Dreamcast GDI and its tracks, a
        Switch base with its update and DLC, a DOS or Windows install. Read
        file by file they surface as games called `track03` and `SETUP`.
        `_is_collection` keeps a folder of separate cartridges file by file.
        """
        return len(cls._under_platforms(folders)) == 2

    #: Files that say how to launch the rest of a game folder: a playlist or a
    #: disc sheet. Without one, the largest file is the game.
    LAUNCH_FILES = (".m3u", ".gdi", ".cue", ".ccd", ".mds")

    #: A game folder stops being read past this many ROM-looking files; the
    #: game is still listed from what was read. The largest seen is ~1,900.
    GAME_FOLDER_MAX_FILES = 20_000

    #: Cartridge dumps: one file is one whole game. A folder of several of
    #: these with different titles is somebody's grouping -- `snes/USA/`,
    #: `nes/Hacks/` -- not one game, so its files stay games of their own.
    #: `.bin` is left out on purpose: it is a Genesis cartridge and also every
    #: CD track and Xbox data file there is.
    CARTRIDGE_ROMS = frozenset({
        ".nes", ".fds", ".unf", ".sfc", ".smc", ".fig", ".swc", ".gb", ".gbc",
        ".gba", ".n64", ".z64", ".v64", ".nds", ".3ds", ".md", ".gen", ".smd",
        ".sms", ".gg", ".32x", ".sg", ".pce", ".sgx", ".a26", ".a52", ".a78",
        ".lnx", ".j64", ".ngp", ".ngc", ".ws", ".wsc", ".vb", ".min", ".vec",
    })

    @staticmethod
    def _bare_title(stem: str) -> str:
        return re.sub(r"[\(\[][^\)\]]*[\)\]]", "", stem).strip().casefold()

    #: Archives a cartridge set is usually kept in, one game per archive.
    CARTRIDGE_ARCHIVES = frozenset({".zip", ".7z"})

    def _is_collection(self, folder: Path, files: list[Path]) -> bool:
        """Whether a folder groups separate cartridge games rather than holding one.

        Under a cartridge platform, its own extensions (Genesis `.bin`) and
        zipped cartridges count too. A disc or PC game folder holding several
        archives or `.bin` tracks is still one game.
        """
        direct = [f for f in files if f.parent == folder]
        if len(direct) < 2 or any(f.suffix.lower() in self.LAUNCH_FILES for f in files):
            return False
        cartridges = self.CARTRIDGE_ROMS
        platform = resolve_platform(self._resolve_folder_platform(folder.parent.name))
        if platform is not None and platform.media == CARTRIDGE:
            cartridges = cartridges | self.CARTRIDGE_ARCHIVES | set(platform.extensions)
        if not all(f.suffix.lower() in cartridges for f in direct):
            return False
        return len({self._bare_title(f.stem) for f in direct}) > 1

    def _scan_dir(self, directory: Path, exts: set[str], failures: list):
        """One directory's subfolders and ROM-looking files, as `(path, is_dir)`.

        Hidden folders and NAND stores are left out. A read that fails is
        recorded in `failures` rather than ending the scan.
        """
        try:
            for entry in self._directory_entries(directory):
                try:
                    if self._fs_call(lambda: entry.is_dir(follow_symlinks=False)):
                        if not self._skipped_dir(entry.name, directory):
                            yield Path(entry.path), True
                    elif ((os.path.splitext(entry.name)[1].lower() in exts
                           or self._is_package_header(entry.name, directory)
                           or self._is_wiiu_title(entry.name, directory))
                          and self._fs_call(entry.is_file)):
                        yield Path(entry.path), False
                except OSError as err:
                    failures.append(type(err).__name__)
        except OSError as err:
            failures.append(type(err).__name__)

    def _is_on_platform(self, path: Path, slug: str) -> bool:
        raw = self._platform_of(path.parts[len(self._root.parts):])
        platform = resolve_platform(self._resolve_folder_platform(raw))
        return platform is not None and platform.slug == slug

    def _is_xbox360_path(self, path: Path) -> bool:
        return self._is_on_platform(path, "xbox360")

    def _is_wiiu_title(self, name: str, directory: Path) -> bool:
        """Whether this is the `title.tmd` of an installable Wii U game.

        A game kept the way the console installs it is a folder of numbered
        `.app` files, none of which looks like a ROM. Its `title.tmd` stands
        for it. The title ID inside tells a game from an update or DLC, which
        are laid out the same way and are not games of their own.
        """
        if (name.lower() != "title.tmd"
                or len(self._under_platforms(directory.parts[len(self._root.parts):])) != 2
                or not self._is_on_platform(directory / name, "wiiu")):
            return False
        return self._fs_call(lambda: wiiu_tmd_role(directory / name)) == BASE

    def _is_package_header(self, name: str, directory: Path) -> bool:
        """Whether an extensionless file is an Xbox 360 GoD/XBLA package header.

        A Games-on-Demand or XBLA game has no file with an extension to find:
        its header is a bare ID beside its `.data` parts. Without this, an
        imported GoD folder holds no "ROM-looking" file and is never listed.
        """
        if "." in name or not self._is_xbox360_path(directory / name):
            return False
        sibling = directory / f"{name}.data"
        try:
            has_data = stat.S_ISDIR(self._fs_call(sibling.lstat).st_mode)
        except FileNotFoundError:
            has_data = False
        if not is_xbox360_package_header(name, directory.name, has_data):
            return False
        if has_data or directory.name.lower() in XBOX360_GAME_CONTENT:
            return True
        # Known only by its content-ID name: its header has the last word, so
        # a stripped DLC or title update is not listed as a game.
        head = self._fs_call(lambda: read_head(directory / name, XBOX360_HEADER_SIZE))
        return xbox360_package_is_game(head) is True

    def _game_files(self, folder: Path, exts: set[str], failures: list) -> list[Path]:
        """Every ROM-looking file under one game folder, at any depth."""
        files: list[Path] = []
        pending = deque([folder])
        while pending and len(files) < self.GAME_FOLDER_MAX_FILES:
            for path, is_dir in self._scan_dir(pending.popleft(), exts, failures):
                if is_dir:
                    pending.append(path)
                    continue
                files.append(path)
                if len(files) >= self.GAME_FOLDER_MAX_FILES:
                    break
        return files

    def _launch_file(self, files: list[Path]) -> Path:
        """The file that stands for a game folder.

        Its playlist or disc sheet; else an Xbox 360 game's `default.xex`, the
        shallowest one, which is what a console or Xenia boots; else its
        largest file.
        """
        for ext in self.LAUNCH_FILES:
            sheets = [f for f in files if f.suffix.lower() == ext]
            if sheets:
                return min(sheets, key=lambda f: (len(f.parts), str(f)))
        executables = [f for f in files if f.name.lower() == "default.xex" and self._is_xbox360_path(f)]
        if executables:
            return min(executables, key=lambda f: (len(f.parts), str(f)))

        def size(path: Path) -> int:
            try:
                return self._fs_call(lambda: path.stat().st_size)
            except OSError:
                return -1
        return max(files, key=lambda f: (size(f), str(f)))

    def _without_unpacked_archives(self, files: list[Path]) -> list[Path]:
        """`files` minus archives that sit beside the ROM they unpacked to.

        Twins are matched within one folder, so `nes/Contra.zip` and
        `famicom/Contra.nes` are still two games.
        """
        unpacked = {(f.parent, f.stem.casefold()) for f in files
                    if f.suffix.lower() not in self.ARCHIVES}
        return [f for f in files if f.suffix.lower() not in self.ARCHIVES
                or (f.parent, f.stem.casefold()) not in unpacked]

    def _is_unpacked_archive(self, path: Path, unpacked: set[str]) -> bool:
        """Whether this loose archive sits beside the ROM it was unpacked to.

        `Game.zip` next to `Game.nes` is one game, not two. The archive is
        left over from a download client or an in-library extraction, and
        listing both put the same game on the Library page twice. An archive
        with no unpacked twin is still a game (arcade sets ship as zips).
        """
        return (path.suffix.lower() in self.ARCHIVES
                and path.stem.casefold() in unpacked)

    def _games(self, exts: set[str], failures: list):
        """Every `(game, launch file)` under the root, breadth-first and unsorted.

        A loose ROM is its own launch file; a game folder is read whole and
        stands for one game.
        """
        depth = len(self._root.parts)
        pending = deque([self._root])
        while pending:
            # Loose ROMs stream as they are found, so a capped read still stops
            # early; archives wait for the end of the directory, when it is
            # known whether each one sits beside the ROM it unpacked to.
            unpacked: set[str] = set()
            archives: list[Path] = []
            for path, is_dir in self._scan_dir(pending.popleft(), exts, failures):
                if not is_dir:
                    if path.suffix.lower() in self.ARCHIVES:
                        archives.append(path)
                        continue
                    unpacked.add(path.stem.casefold())
                    yield path, path
                elif not self._is_game_dir(path.parts[depth:]):
                    pending.append(path)
                elif files := self._game_files(path, exts, failures):
                    if self._is_collection(path, files):
                        yield from ((f, f) for f in self._without_unpacked_archives(files))
                    else:
                        yield path, self._launch_file(files)
            yield from ((a, a) for a in archives
                        if not self._is_unpacked_archive(a, unpacked))

    def _walk(self, limit: int):
        """Stream up to `limit` games; raise on any folder that could not be read."""
        if not self.configured or limit <= 0:
            return
        failures: list[str] = []
        yield from islice(self._games(self._extensions(), failures), limit)
        if failures:
            raise FolderScanError(failures)

    @staticmethod
    def _title_of(game: Path, launch: Path, exts: set[str]) -> str:
        """A loose ROM's stem, or a game folder's name.

        A folder named the ES-DE way, `Cosmic Spacehead.dos`, loses that suffix;
        `Shenmue (NA, Rev 1.003)` keeps its dots, since `.003)` is no extension.
        """
        if game == launch:
            return game.stem
        stem, ext = os.path.splitext(game.name)
        return stem if stem and ext.lower() in exts else game.name

    def iter_games(self, limit: int | None = None):
        """Read a folder once for progressive refresh; propagate incomplete reads."""
        depth = len(self._root.parts)
        exts = self._extensions()
        for game, launch in self._walk(self.MAX_SCAN if limit is None else limit):
            raw_plat = self._platform_of(launch.parts[depth:])
            yield Game(id=str(launch), name=self._title_of(game, launch, exts),
                       platform=self._resolve_folder_platform(raw_plat),
                       extension=launch.suffix.lower(),
                       file_name=launch.name, local_path=str(launch),
                       folder="" if game == launch else str(game))

    # Past this many top-level folders the check stops being cheap, and the
    # library is read in full instead.
    FINGERPRINT_DIRS = 5_000

    def fingerprint(self) -> tuple | None:
        """The root's and each top-level folder's modification time.

        Adding, removing or renaming a file changes its directory's mtime, and
        every frontend layout puts ROMs one level under the root, so this sees
        an import without listing a single platform folder. A change deeper
        than that waits for the periodic full read.
        """
        if not self.configured:
            return None
        root = self._root
        marks = [("", self._fs_call(lambda: root.stat().st_mtime_ns))]
        for entry in self._directory_entries(root):
            if not self._fs_call(lambda: entry.is_dir(follow_symlinks=False)):
                continue
            if len(marks) > self.FINGERPRINT_DIRS:
                return None
            marks.append((entry.name, self._fs_call(
                lambda: entry.stat(follow_symlinks=False).st_mtime_ns)))
        return tuple(sorted(marks))

    def reachable(self) -> bool:
        """Whether the directory is there. Cheap, because a page waits on it."""
        try:
            return self.configured and self._root.is_dir()
        except OSError as err:
            log.warning("folder library unreachable: %s", err.__class__.__name__)
            return False

    def count(self) -> int:
        """Count bounded readable games; expose incomplete reads as failures."""
        try:
            return sum(1 for _ in self._walk(self.MAX_SCAN))
        except FolderScanError as err:
            if set(err.folder_failures) == {"FileNotFoundError"} and not self._root.exists():
                return 0
            raise

    def games(self, limit: int = 60, offset: int = 0,
              timeout: int | None = None) -> list[Game]:
        """One game per loose ROM file, and one per game folder.

        The platform is the folder under the root, because that is the layout
        every one of these frontends imposes -- and it is the same layout the
        importer writes, so a ROM filed by ROMarr lands where it will be found.
        """
        from itertools import islice

        try:
            return list(islice(self.iter_games(limit=offset + limit), offset, offset + limit))
        except FolderScanError as err:
            if set(err.folder_failures) == {"FileNotFoundError"} and not self._root.exists():
                return []
            raise

    def rescan(self, platform_slug: str | None = None) -> bool:
        """Nothing to tell. The file is on disk; the frontend finds it.

        True rather than False for the same reason as Gaseous: nothing failed,
        and reporting failure would mark every successful import as half-broken.
        """
        return True


class GameyfinLibrary(FolderLibrary):
    """Gameyfin, integrated the only way its architecture allows.

    Gameyfin v2 is a Vaadin server-side application with no public REST API to
    query or to trigger a scan through -- and it does not need one: it watches
    its library directories and picks up new files itself. So the durable
    integration is the same one every folder frontend gets: file the ROM into
    a directory Gameyfin watches, and its own watcher does the rest. Listed as
    its own type rather than hidden behind "Folder" so the Libraries page can
    say Gameyfin plainly and this docstring has somewhere to live.
    """

    name = "Gameyfin"


class GameVaultLibrary(FolderLibrary):
    """GameVault, which watches its ``/files`` volume and indexes what lands.

    Like Gameyfin, the folder is the integration; ROMarr also renames each
    imported file to GameVault's naming convention (see gamevault.py).
    """

    name = "GameVault"


class RetroBatLibrary(FolderLibrary):
    """A local or mounted RetroBat roms directory."""

    name = "RetroBat"


# ROMarr slugs that differ from RetroBat's es_systems.cfg system names.
RETROBAT_FOLDERS = {
    "amiga": "amiga500",
    "amiga-cd32": "amigacd32",
    "acpc": "amstradcpc",
    "atari-st": "atarist",
    "atari8bit": "atari800",
    "cpet": "pet",
    "dc": "dreamcast",
    "genesis-slash-megadrive": "megadrive",
    "neo-geo-cd": "neogeocd",
    "neo-geo-pocket": "ngp",
    "neo-geo-pocket-color": "ngpc",
    "ngc": "gamecube",
    "pc-fx": "pcfx",
    "philips-cd-i": "cdi",
    "sega32": "sega32x",
    "pc-8800-series": "pc88",
    "pc-9800-series": "pc98",
    "sharp-x68000": "x68000",
    "sinclair-zx81": "zx81",
    "sms": "mastersystem",
    "turbografx16--1": "pcengine",
    "turbografx-16-slash-pc-engine-cd": "pcenginecd",
    "vic-20": "vic20",
    "win": "windows",
    "wonderswan-color": "wonderswancolor",
    "zxs": "zxspectrum",
}


# ------------------------------------------------------- many servers, one arr --
#
# One library was a fair simplification until it wasn't. People run more than
# one: a RomM for the household and a second for a child's device, a Retrom
# next to a RomM, or a spare instance on a NAS. Radarr and Sonarr solved the
# same shape with multiple root folders, and Overseerr with multiple downstream
# servers and per-request routing, which is the model borrowed here.
#
# Each server carries its own filesystem path, because they are separate
# applications with separate library roots. Sharing one path between two
# libraries is allowed -- some people do point RomM and Retrom at the same tree
# -- but it is not assumed.

SECRET_PLACEHOLDER = "********"

_FIELD = lambda name, label, kind="text", default="", **kw: {  # noqa: E731
    "name": name, "label": label, "type": kind, "default": default, **kw
}

_COMMON_LIBRARY_FIELDS = [
    _FIELD("name", "Name"),
    _FIELD("enable", "Enable", "bool", True),
    _FIELD("url", "URL", default="http://localhost:8080"),
    _FIELD("path", "Library path", help="Where ROMs are filed for THIS server, "
                                       "as ROMarr sees it"),
    _FIELD("layout", "Folder structure", "select", "",
           options=[["", "Use the global default"],
                    ["flat", "Structure A — platform/rom"],
                    ["nested", "Structure B — platform/roms/rom"]],
           help="RomM's Structure A or B, for this server. Empty follows the "
                "Media Management default."),
    _FIELD("is_default", "Default", "bool", False,
           help="Every platform without its own rule is filed here. Tick it "
                "on the library that should get everything else."),
    _FIELD("platforms", "Platforms", "list",
           help="Platforms that always go to this library. Every other "
                "platform goes to the library marked Default, or to the first "
                "enabled library when none is marked. So left empty, this "
                "library gets nothing unless it is that fallback library."),
]

#: Box art and metadata on disk for a folder an EmulationStation frontend
#: reads (#542). Off unless chosen: a frontend's media folder is somewhere
#: people curate by hand, and nothing should appear in it unasked.
_SCRAPE_FIELDS = [
    _FIELD("scrape_media", "Scrape media", "select", "",
           options=[["", "Off"],
                    ["es-de", "ES-DE: downloaded_media and gamelists folders"],
                    ["legacy", "EmulationStation, RetroBat or Batocera: images folder and gamelist.xml beside the ROMs"]],
           help="After an import, save the cover from your metadata provider "
                "(Settings, Metadata) where the frontend looks, and fill in "
                "gamelist.xml. Existing media and gamelist fields are never "
                "replaced. Scrape media on the Libraries page does the files "
                "already there."),
    _FIELD("scrape_screenshots", "Also screenshots", "bool", False,
           help="ScreenScraper only. Each one is another download."),
    _FIELD("scrape_marquees", "Also marquees (wheel logos)", "bool", False,
           help="ScreenScraper only."),
    _FIELD("media_path", "ES-DE media folder",
           help="ES-DE's downloaded_media folder as ROMarr sees it. Empty uses "
                "downloaded_media inside the library path; gamelists go in the "
                "gamelists folder beside it."),
]

LIBRARY_TYPES = {
    "romm": {
        "label": "RomM",
        "default_port": 8080,
        "fields": _COMMON_LIBRARY_FIELDS + [
            _FIELD("public_url", "Browser URL",
                   help="The address you open RomM at, e.g. https://romm.example.com. "
                        "Open in RomM links use it; the URL above stays the address "
                        "ROMarr connects to. Set it when RomM signs in through OIDC: "
                        "a login started on the LAN address cannot finish on the public one."),
            _FIELD("username", "Username"),
            _FIELD("password", "Password", "secret"),
            _FIELD("api_key", "API Token", "secret"),
        ],
    },
    "gaseous": {
        "label": "Gaseous",
        "default_port": 80,
        "fields": _COMMON_LIBRARY_FIELDS + [
            _FIELD("username", "Email", help="Gaseous logs in with an email address"),
            _FIELD("password", "Password", "secret"),
            _FIELD("api_key", "API Key", "secret"),
        ],
    },
    "retrom": {
        "label": "Retrom",
        "default_port": 5101,
        "fields": _COMMON_LIBRARY_FIELDS + [
            _FIELD("api_key", "API Key", "secret"),
        ],
    },
    "jellyemu": {
        "label": "Jellyfin / JellyEmu",
        "default_port": 8096,
        "fields": _COMMON_LIBRARY_FIELDS + [
            _FIELD("public_url", "Browser URL",
                   help="Public Jellyfin URL used for Play in JellyEmu deep links (optional)."),
            _FIELD("api_key", "Jellyfin API Key", "secret",
                   help="Create in Jellyfin Dashboard -> API Keys"),
            _FIELD("library_id", "Games Library ID",
                   help="Optional Jellyfin ParentId to scope scans & listing to your Games library only"),
        ],
    },
    "folder": {
        "label": "Folder",
        "default_port": 0,
        # No URL and no credentials: there is no server. Offering an address
        # field would invite somebody to fill it in and then wonder why nothing
        # connects.
        "fields": [f for f in _COMMON_LIBRARY_FIELDS if f["name"] != "url"] + _SCRAPE_FIELDS,
    },
    "retrobat": {
        "label": "RetroBat",
        "default_port": 0,
        "fields": [f if f["name"] != "path" else
                   {**f, "help": "RetroBat's roms folder as ROMarr sees it. "
                                 "Update the gamelist in RetroBat after importing."}
                   for f in _COMMON_LIBRARY_FIELDS if f["name"] not in ("url", "layout")]
                  + [f for f in _SCRAPE_FIELDS if f["name"] != "media_path"],
    },
    "gamevault": {
        "label": "GameVault",
        "default_port": 0,
        # GameVault watches its /files volume itself, so the path is the
        # integration. It indexes PC games only, so route PC platforms here.
        "fields": [f if f["name"] != "path" else
                   {**f, "help": "GameVault's /files volume as ROMarr sees it. GameVault "
                                 "indexes PC games only, so set Platforms to win or linux; "
                                 "imported files are renamed to Title (vX) (Year)"}
                   for f in _COMMON_LIBRARY_FIELDS if f["name"] != "url"],
    },
    "gameyfin": {
        "label": "Gameyfin",
        "default_port": 0,
        # Same shape as Folder on purpose: Gameyfin watches its library
        # directories itself, so the path IS the integration. See
        # GameyfinLibrary for why there is no URL to give it.
        "fields": [f if f["name"] != "path" else
                   {**f, "help": "A directory Gameyfin watches as a library; "
                                 "its own watcher picks up what ROMarr files"}
                   for f in _COMMON_LIBRARY_FIELDS if f["name"] != "url"],
    },
    "komga": {
        "label": "Komga (Books, Comics & Manuals)",
        "default_port": 25600,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Internal or LAN Komga URL, e.g. http://192.168.0.97:25600"),
            _FIELD("public_url", "Browser URL", help="Public Komga URL for pop-out links, e.g. https://comics.example.com"),
            _FIELD("api_key", "Komga API Key", "secret", help="Create in Komga Account Settings -> API Keys (sent as X-API-Key)"),
            _FIELD("username", "Email (optional)", help="Optional Basic Auth email if not using an API key"),
            _FIELD("password", "Password (optional)", "secret"),
        ],
    },
    "kavita": {
        "label": "Kavita (Books, Comics & Guides)",
        "default_port": 5000,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Internal or LAN Kavita URL, e.g. http://192.168.0.50:5000"),
            _FIELD("public_url", "Browser URL", help="Public Kavita URL (optional)"),
            _FIELD("api_key", "API Key", "secret", help="Kavita OPDS / API key"),
        ],
    },
    "plex": {
        "label": "Plex (Game Soundtracks & Music)",
        "default_port": 32400,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Internal or LAN Plex URL, e.g. http://192.168.0.95:32400"),
            _FIELD("public_url", "Browser URL", help="Public Plex URL (optional)"),
            _FIELD("api_key", "Plex Token", "secret", help="X-Plex-Token for music & soundtrack library access"),
            _FIELD("library_id", "Music Library Section Key (optional)", help="Optional Plex section key to scope Music browsing"),
        ],
    },
    "navidrome": {
        "label": "Navidrome / Subsonic (Music)",
        "default_port": 4533,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Navidrome or Subsonic server URL"),
            _FIELD("public_url", "Browser URL", help="Public URL (optional)"),
            _FIELD("username", "Username"),
            _FIELD("password", "Password", "secret"),
            _FIELD("api_key", "API Token (optional)", "secret"),
        ],
    },
    "ggrequestz": {
        "label": "GG Requestz (Game Requests)",
        "default_port": 3000,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Internal or LAN GG Requestz URL, e.g. http://192.168.0.181:3000"),
            _FIELD("public_url", "Browser URL", help="Public GG Requestz URL, e.g. https://gamereq.example.com"),
            _FIELD("username", "Username or Email (optional)", help="Optional GG Requestz basic-auth account for automatic shell sign-in"),
            _FIELD("password", "Password (optional)", "secret"),
            _FIELD("api_key", "API Key (optional)", "secret"),
        ],
    },
    "webapp": {
        "label": "Custom Web Shell",
        "default_port": 80,
        "companion": True,
        "fields": [
            _FIELD("url", "URL", help="Any self-hosted web frontend (Audiobookshelf, Calibre-Web, Stump, etc.)"),
            _FIELD("public_url", "Browser URL", help="Public URL (optional)"),
            _FIELD("api_key", "API Key / Token (optional)", "secret"),
            _FIELD("username", "Username (optional)"),
            _FIELD("password", "Password (optional)", "secret"),
        ],
    },
}

COMPANION_LIBRARY_TYPES = frozenset({
    k for k, spec in LIBRARY_TYPES.items() if spec.get("companion")
})


@dataclass(frozen=True)
class CompanionShellConfig:
    kind: str
    base_url: str
    api_key: str = ""
    username: str = ""
    password: str = ""
    public_url: str = ""
    library_id: str = ""


class CompanionShellLibrary:
    """Companion media or web-shell server (Komga, Plex, Kavita, GG Requestz, etc.).

    Implements the Library protocol so Settings -> Libraries can test and manage
    it alongside game libraries, while keeping ROM counts and ROM routing untouched.
    """

    BACKGROUND_TIMEOUT: int = 15

    def __init__(self, config: CompanionShellConfig,
                 session: requests.Session | None = None):
        self._config = config
        self._session = session or requests.Session()

    @property
    def name(self) -> str:
        return self._config.kind or "companion"

    def configured(self) -> bool:
        return bool(self._config.base_url.strip())

    def reachable(self) -> bool:
        if not self.configured():
            return False
        base = self._config.base_url.rstrip("/")
        kind = self._config.kind.lower()
        headers: dict[str, str] = {"Accept": "application/json, text/html"}
        auth = None
        if self._config.api_key:
            if kind == "plex":
                headers["X-Plex-Token"] = self._config.api_key
            elif kind == "komga":
                headers["X-API-Key"] = self._config.api_key
            else:
                headers["X-Api-Key"] = self._config.api_key
                headers["Authorization"] = f"Bearer {self._config.api_key}"
        elif self._config.username and self._config.password:
            auth = (self._config.username, self._config.password)
        probe = base
        if kind == "komga" and (self._config.api_key or auth):
            probe = f"{base}/api/v1/libraries"
        elif kind == "plex" and self._config.api_key:
            probe = f"{base}/library/sections"
        try:
            r = self._session.get(probe, headers=headers, auth=auth, timeout=6, allow_redirects=True)
            return r.status_code < 500
        except requests.RequestException:
            return False

    def count(self) -> int:
        return 0

    def games(self, limit: int = 60, offset: int = 0,
              platform_slug: str | None = None,
              timeout: int | None = None) -> list[Game]:
        return []

    def rescan(self, platform_slug: str | None = None) -> bool:
        return False


# --------------------------------------------------- out-of-tree backends --
#
# The four backends above are compiled in, and for a long time that was the
# whole list -- `build_library_from_config` was an if-chain, so the only way to
# teach ROMarr a new library server was to edit this file and ship a release.
# That is the wrong shape for the long tail. New self-hosted library servers
# appear faster than any one project can absorb them, some are private or
# pre-release and cannot be named in a public tree at all, and a house with an
# in-development server should not have to fork ROMarr to file into it.
#
# So a backend is registrable. A driver is a module that calls
# `register_library_backend` with a label, a field list and a builder; ROMarr
# then treats it exactly like a compiled-in one -- it appears in the Libraries
# page schema, routes by platform, redacts its secrets and imports into it,
# with no further wiring. Registration mutates LIBRARY_TYPES rather than
# shadowing it so every existing reader picks it up without knowing this
# mechanism exists.

#: kind -> callable(cfg) -> Library, for backends registered at runtime.
_REGISTERED: dict[str, callable] = {}


def register_library_backend(kind: str, *, label: str, build,
                             fields: list | None = None,
                             default_port: int = 0,
                             common_fields: bool = True) -> None:
    """Teach ROMarr a library backend defined outside this file.

    `build` takes the stored config dict and returns something satisfying the
    Library protocol. `fields` are added to the standard name/enable/url/path
    set unless `common_fields` is False, in which case they are the whole form.

    Re-registering a kind replaces it, so a driver can be reloaded in place;
    the compiled-in four are refused, because silently swapping the meaning of
    "romm" underneath an existing configuration would be a data-loss bug rather
    than an extension.
    """
    kind = (kind or "").strip().lower()
    if not kind:
        raise ValueError("a backend kind cannot be empty")
    if kind in LIBRARY_KINDS:
        raise ValueError(f"{kind!r} is a built-in backend and cannot be replaced")
    if not callable(build):
        raise TypeError("build must be callable")

    base = list(_COMMON_LIBRARY_FIELDS) if common_fields else []
    LIBRARY_TYPES[kind] = {
        "label": label,
        "default_port": default_port,
        "fields": base + list(fields or []),
        # Marks the row as not shipped with ROMarr, so the UI can say where it
        # came from instead of implying the project supports it.
        "external": True,
    }
    _REGISTERED[kind] = build
    log.info("registered library backend %r (%s)", kind, label)


def registered_backends() -> tuple[str, ...]:
    """Kinds added at runtime, in registration order."""
    return tuple(_REGISTERED)


def load_backend_plugins(directory: str | None = None) -> list[str]:
    """Import every driver in the backends directory.

    Drop-in rather than packaged: a driver is one file in a directory ROMarr
    is pointed at, which is the lowest-ceremony thing that works for a private
    or site-local backend -- no build, no publish, no entry point.

    A driver that raises is logged and skipped. One bad file must not stop the
    service, for the same reason one bad row in the settings file does not:
    the fix would then be locked behind the UI it prevented from starting.
    """
    import importlib.util

    from pathlib import Path

    root = Path(directory or os.environ.get("ROMARR_BACKENDS_DIR", "")
                or "/opt/romarr/backends")
    loaded: list[str] = []
    if not root.is_dir():
        return loaded

    for path in sorted(root.glob("*.py")):
        if path.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                f"romarr_backend_{path.stem}", path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception as err:  # noqa: BLE001 - a driver may fail any way
            log.warning("library backend %s failed to load: %s: %s",
                        path.name, err.__class__.__name__, err)
            continue
        loaded.append(path.stem)
    return loaded


def redact_library(cfg: dict) -> dict:
    """A library configuration safe to send to a browser."""
    spec = LIBRARY_TYPES.get(str(cfg.get("type") or "").lower(), {})
    secrets = {f["name"] for f in spec.get("fields", []) if f["type"] == "secret"}
    return {
        k: (SECRET_PLACEHOLDER if k in secrets and v else v)
        for k, v in cfg.items()
    }


def library_credential_origin(value: object) -> tuple[str, str, int] | None:
    """Identify the HTTP origin eligible to reuse stored library credentials."""
    try:
        raw = str(value or "").strip()
        if "\\" in raw or any(ord(char) < 33 or ord(char) == 127 for char in raw):
            return None
        url = urlsplit(raw)
        if (url.scheme not in ("http", "https") or not url.hostname or "%" in url.netloc
                or url.username is not None or url.password is not None):
            return None
        port = url.port
        if port == 0:
            return None
        return url.scheme, url.hostname, port if port is not None else (443 if url.scheme == "https" else 80)
    except ValueError:
        return None


def merge_library_secrets(new: dict, old: dict | None) -> dict:
    """Reuse masked values only for the same backend type and credential origin."""
    kind = str(new.get("type") or "").strip().lower()
    origin = library_credential_origin(new.get("url"))
    retain = (old is not None and str(old.get("type") or "").strip().lower() == kind
              and origin is not None and library_credential_origin(old.get("url")) == origin)
    spec = LIBRARY_TYPES.get(kind, {})
    for field in spec.get("fields", []):
        if field["type"] != "secret":
            continue
        name = field["name"]
        if new.get(name) in (SECRET_PLACEHOLDER, "", None):
            new[name] = (old or {}).get(name, "") if retain else ""
    return new


def build_library_from_config(cfg: dict, *, platform_folders: dict[str, str] | None = None):
    """Construct one backend from a stored library entry.

    Returns None for an unknown kind rather than raising: one bad row in the
    settings file must not stop the service from starting, or a typo in the
    Libraries page becomes an outage that cannot be fixed through the UI that
    caused it.
    """
    from .clients import Romm, RommConfig  # local import: avoids a cycle

    kind = str(cfg.get("type") or "").strip().lower()
    url = cfg.get("url", "")
    key = cfg.get("api_key", "")
    user = cfg.get("username", "")
    pw = cfg.get("password", "")
    folders: dict[str, str] = {}
    for source in (platform_folders, cfg.get("platform_folders")):
        if isinstance(source, dict):
            for slug, folder in source.items():
                clean_slug = str(slug or "").strip().lower()
                clean_folder = str(folder or "").strip()
                if clean_slug and clean_folder:
                    folders[clean_slug] = clean_folder

    if kind == "gaseous":
        return GaseousLibrary(GaseousConfig(base_url=url, api_key=key,
                                            username=user, password=pw))
    if kind == "retrom":
        return RetromLibrary(RetromConfig(base_url=url, api_key=key))
    if kind == "jellyemu":
        return JellyEmuLibrary(JellyEmuConfig(
            base_url=url,
            api_key=key,
            library_id=str(cfg.get("library_id") or ""),
            public_url=str(cfg.get("public_url") or ""),
        ))
    if kind == "folder":
        return FolderLibrary(FolderConfig(root=cfg.get("path", ""), platform_folders=folders))
    if kind == "retrobat":
        return RetroBatLibrary(FolderConfig(root=cfg.get("path", ""), platform_folders=folders))
    if kind == "gameyfin":
        return GameyfinLibrary(FolderConfig(root=cfg.get("path", ""), platform_folders=folders))
    if kind == "gamevault":
        return GameVaultLibrary(FolderConfig(root=cfg.get("path", ""), platform_folders=folders))
    if kind == "romm":
        return Romm(RommConfig(base_url=url, username=user, password=pw,
                               api_token=key))
    if kind in COMPANION_LIBRARY_TYPES:
        return CompanionShellLibrary(CompanionShellConfig(
            kind=kind,
            base_url=url,
            api_key=key,
            username=user,
            password=pw,
            public_url=str(cfg.get("public_url") or ""),
            library_id=str(cfg.get("library_id") or ""),
        ))
    # A registered driver is consulted after the built-ins, never before, so
    # no out-of-tree file can take over a shipped backend.
    builder = _REGISTERED.get(kind)
    if builder is not None:
        try:
            return builder(cfg)
        except Exception as err:  # noqa: BLE001 - a driver may fail any way
            log.warning("library backend %r failed to build: %s: %s",
                        kind, err.__class__.__name__, err)
            return None
    log.warning("ignoring library of unknown kind %r", kind)
    return None


def route_library(configs: list[dict], platform_slug: str) -> dict | None:
    """Which library entry a request for this platform belongs to.

    A platform rule wins over the default, because naming a platform is the more
    specific statement -- the same precedence a longest-prefix path mapping uses.
    With no rule and no default marked, the first enabled entry is used rather
    than none: an install with exactly one library must not have to know that
    "default" was a box it needed to tick.
    """
    enabled = [
        c for c in configs
        if c.get("enable", True)
        and str(c.get("type") or "").strip().lower() not in COMPANION_LIBRARY_TYPES
    ]
    if not enabled:
        return None
    if platform_slug:
        for cfg in enabled:
            platforms = cfg.get("platforms") or []
            if isinstance(platforms, str):
                platforms = [p.strip() for p in platforms.split(",") if p.strip()]
            if platform_slug in platforms:
                return cfg
    for cfg in enabled:
        if cfg.get("is_default"):
            return cfg
    return enabled[0]
