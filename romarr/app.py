"""ROMarr's HTTP service and web UI.

Deliberately stdlib-only for the server itself: this runs in a 512MB LXC beside
a download client and a database, and an *arr that needs a web framework to
answer six routes is an *arr that is harder to install than the thing it
automates.

The API is shaped like the other *arr applications -- /api/v1/<noun>, with the
same nouns wherever the concept is the same -- so anything that already speaks
Radarr or Sonarr is not surprised here. Where a concept genuinely differs it is
renamed rather than faked: there is no Calendar, because a ROM has no air date,
and a Quality Profile ranks regions rather than bitrates.

Routes:
  GET  /                       the UI
  GET  /api/v1/game            the library, from RomM
  GET  /api/v1/wanted/missing  requested and not yet imported
  GET  /api/v1/queue           in flight
  GET  /api/v1/history         what happened
  GET  /api/v1/indexer         Prowlarr's indexers (read-only)
  GET  /api/v1/downloadclient  download clients and whether they answer
  GET  /api/v1/config          settings
  PUT  /api/v1/config          partial settings update
  GET  /api/v1/system/status   health of every dependency
  GET  /api/v1/system/counts   badge counts for the nav
  POST /api/v1/command         run a task
  GET  /api/v1/log             recent events
  POST /api/request            request one game
  POST /api/v1/webhook         accept a request event from a front-end
"""

from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import inspect
import dataclasses
import json
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from copy import copy, deepcopy
import logging
from typing import NamedTuple
import os
import platform as host_platform
import socket
import ssl
import pathlib
import re
import threading
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from http import client as http_client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, unquote_plus, urlparse, urlsplit, urlunsplit

import time
import unicodedata

import requests

from .backlog import BacklogStore, pc_intel_links
from .scene_feed import SceneFeed
from .time_to_beat import TimeToBeat
from .play_journal import MAX_IMAGE_BYTES as SCREENSHOT_MAX_BYTES
from . import discover_saved, gamevault, i18n, lancache, nexus_mods, release_classifier, ui_themes, update_retention
from . import retro_metadata, scrape_media
from . import save_sync  # noqa: F401 - game saves across devices
from .library_doctor import scan_library_health
from .revision_upgrades import compare_upgrade, scan_upgrade_candidates
from .libraries import (
    FolderScanError, LIBRARY_TYPES, RETROBAT_FOLDERS, build_library, build_library_from_config, library_counts, library_fingerprint,
    initial_library_kind, lite_install, load_backend_plugins, merge_library_secrets, redact_library, rom_file_extensions, route_library,
)
from .clients import QBittorrent, QbitConfig, QbitAuthenticationError, Romm, RommConfig
from . import soundtracks as soundtracks_mod
from . import hub  # ROM Hub bridge -- the Cartridge plugin layer
from . import health, support_bundle  # Health page, redacted support bundle
from . import plugin_dashboard  # per-plugin dashboard (settings, how-to, try it)
from .discord_bot import DiscordBot
from . import clamav, scanners, nup, mdm
from . import repack_unpack
from .emulators import EmulatorHub
from .libretro import CoreHub
from .cartridge import CartridgeHub
from .emulator_catalog import resource_catalog
from .federation import SHELF_PAGE, platform_slug
from .dat import Dat, DatIndex, dat_from_record, parse_dat
from . import conversion_api
from . import linked_search
from .decompress import run_batch as run_decompress_batch
from . import switch_compress, switch_nsz, switch_pack
from .switch_report import report as build_switch_report
from .titled import classify_tid, TitleDBIndex, build_index as build_titled_index, validate_switch_rom
from .downloaders import (
    Transmission, Blackhole, CLIENT_TYPES, DebridClient, HubDownloader, NZBGet, NzbgetConfig, SABnzbd, SabConfig, SiteDownloader, build_client,
    TorBox, active_torrent_queue_hash, hand_off_with_id, match_queue_item, merge_secrets, pick_client, redact,
)
from .indexers import INDEXER_TYPES, build_indexer, indexer_timeout, merge_indexer_secrets, redact_indexer
from .indexers import Prowlarr, ProwlarrConfig, ProwlarrDownloadError, parse_prowlarr_indexer_ids
from .library import _custom_platform_folder, import_rom, map_remote_path, mapped_download_members, platform_dir
from .selective_import import selected_import_path
from .collections import is_translation
from .auth import DISABLED as AUTH_DISABLED
from .auth import MIN_PASSWORD, SESSION_COOKIE, Auth, new_api_key, parse_cookies
from .capture import MAX_BODY_BYTES as CAPTURE_MAX_BODY
from .capture import Rejected as CaptureRejected
from .capture import index_dir as capture_index_dir
from .capture import ingest as capture_ingest
from .capture import status as capture_status
from .catalogue import (Submission, check_source, facets as hub_facets,
                        search as hub_search, submission_link)
from .frontends import FORMATS as FRONTEND_FORMATS
from .free_game_collector import FreeGameCollector
from .metadata import PROVIDERS as METADATA_PROVIDERS, SECRET_FIELDS as METADATA_SECRET_FIELDS
from .notify import (NOTIFIERS, ON_BAD_DUMP, ON_FAILURE, Message, Notifier,
                     failed, grabbed, import_digest, imported,
                     FIELD_HELP, FIELD_LABELS, send_test,
                     update_available)
from .profiles import Blocklist, ReleaseProfile, release_id, scoped_path
from .upgrade import MANUAL_EXTENSIONS, is_upgrade, merge_tags, scan as scan_directory
from .metadata import (Metadata, calendar as metadata_calendar,
                       igdb_catalog_config, igdb_catalog_platforms, igdb_catalog_search)
from .metadata import discover as metadata_discover
from .metadata import browse_platform as metadata_browse_platform
from .metadata import rawg_platforms
from .openapi import spec as openapi_spec
from .ops import (LogRing, RateLimiter, make_backup, read_backup,
                  render_metrics, to_csv)
from .platforms import PLATFORMS, by_slug, resolve, romm_fs_slug
from .sso import ForwardAuth, trusted_peer
from .totp import Totp
from .playability import (
    DOWNLOAD, MOONLIGHT_KINDS, NCI_DEFAULT_PORT, PAIRING_IS_MANUAL, PLAYERS,
    WOLF, MoonlightHost, PlayerPolicy, RetroArchNCI, StreamServer,
    StreamSources, routes_for, routes_for_file)
from .lists import (DEVICE_REPORT_MAX_BYTES, LIST_TYPES, OWNED_PROVIDERS,
                    device_report, owned_games, owned_provider)
from . import github_metadata, release_controls

#: List-source fields that are credentials: masked on the way out, kept on
#: edit when the form returns the placeholder.
LIST_SECRETS = ("api_key", "openxbl_key", "npsso", "itchio_key",
                "epic_code", "epic_refresh", "ea_token",
                "battlenet_cookie", "battlenet_json", "humble_cookie")
from .scheduler import RetryJobSoon, Scheduler, next_search_due
from .selection import (Release, best_release, clean_group_name, infer_platform,
                        judge, protocol_rank, score,
                        collection_content_kind, collection_content_refusal,
                        package_class)
from .game_packages import (BASE, DEFAULT_PARTS, GAME_FOLDER_LIBRARIES, PACKAGE_PLATFORMS, PARTS,
                            describe_parts, imported_role, normalise_parts)
from . import portal_player, portal_socket
from .store import Event, QueueItem, SeerrRequest, Store, SwitchCompressionJob, now_iso
from .ui import favicon_svg as ui_favicon_svg
from .ui import web_manifest, service_worker, app_icon
from .ui import page as ui_page
from .ui import link_page as ui_link_page
from .ui import login_page as ui_login_page
from .version import compare_key, derive_version, is_unknown
from .sidecars import read_nfo
from .build_info import get_build_info
LIST_ACCOUNT_FIELDS = ("type", "provider", "source", "content", "profile", "url",
                       "steam_id", "gog_username", *LIST_SECRETS)
LIST_SYNC_FIELDS = ("owned_snapshot", "unmatched", "last_sync", "_epic_saved")

log = logging.getLogger(__name__)

#: How long a refused upload's body is waited on before the connection is dropped.
REFUSAL_DRAIN_SECONDS = 5.0


class PendingParts(NamedTuple):
    """The package parts an import should settle, and whether Wanted watches them."""

    asked: set
    monitored: bool


def _asked(parts) -> set:
    """A stored part selection as a set; empty means the game itself."""
    try:
        return set(normalise_parts(parts or None))
    except ValueError:   # a hand-edited state file
        return {BASE}

# Derived, never typed here. A number that has to be retyped on every release is
# how v1.7.0 shipped calling itself 1.6.0 while the Update page offered an
# upgrade to the build already running. See version.py.
VERSION = INSTALLED_VERSION = derive_version()


def _comparable_version(value: object) -> bool:
    """Only well-formed, named versions may be ordered against release tags."""
    text = str(value or "").strip()
    if text[:1].lower() == "v":
        text = text[1:]
    # Local build metadata (+gSHA, +dirty) is not a stable release identity.
    # Use only the release/pre/post spellings supported by compare_key.
    return not is_unknown(value) and bool(re.fullmatch(
        r"\d+(?:\.\d+)*(?:(?:[._-]?(?:dev|alpha|beta|preview|pre|rc|a|b|c)\.?\d*)|(?:[._-]?post\.?\d+))*",
        text, flags=re.IGNORECASE))

# What ROMarr labels its own downloads with, so its jobs are distinguishable
# from everything else in a shared client -- the same reason Radarr and Sonarr
# each use a category of their own.
DEFAULT_CATEGORY = "romarr"


SECRET_MASK = "********"
#: Stored lists whose items carry credentials, and which fields. Metadata
#: providers and connections are also served by dedicated endpoints that mask
#: the same names; import lists use LIST_SECRETS above.
MASKED_ITEM_FIELDS = {
    "metadata_providers": METADATA_SECRET_FIELDS,
    "connections": ("url", "urls", "token", "password", "key", "secret"),
    "import_lists": LIST_SECRETS,
}
SERVER_OWNED_SETTINGS = ("chat_agent", "cloud_storage", "handheld_sync", "owned_devices",
                         "giveaway_history")
_SECRET_KEY_WORDS = ("secret", "password", "token", "passkey", "api_key", "apikey")


def mask_item(item, fields):
    if not isinstance(item, dict):
        return item
    return {k: (SECRET_MASK if k in fields and v else v) for k, v in item.items()}


def redact_query_credentials(value: str) -> str:
    """Hide URL credentials while preserving a useful HTTP log line."""
    def redact(match: re.Match) -> str:
        marker, name, _ = match.groups()
        if unquote_plus(name).casefold() == "apikey":
            return f"{marker}{name}=[REDACTED]"
        return match.group(0)

    # Decode the parameter *name* for the decision, because parse_qs does too:
    # `api%6bey=` authenticates and therefore has to be redacted just as the
    # ordinary spelling is. Leave every non-credential parameter byte-for-byte
    # intact so the access log remains useful.
    return re.sub(r"([?&])([^=&?\s\"]+)=([^&\s\"]*)", redact, str(value))


def category_for(env: dict[str, str], client: str) -> str:
    """The download category for one client, e.g. SABNZBD_CATEGORY.

    Configurable per client because the clients are separate installs with
    separate category lists, and because somebody running two ROMarrs against
    one SABnzbd needs to tell their downloads apart.

    The category does not have to exist in the client beforehand. SABnzbd 5.0.4
    defines *, movies, tv, audio and software out of the box, and `romarr` is
    none of them -- but an undefined category is accepted, kept verbatim on the
    job, and still matched by the history and queue filters this service uses to
    notice a finished download. Verified against a real instance, because the
    alternative reading -- that SABnzbd silently reassigns the job to Default
    and the history filter then never matches -- would be a download that
    completes and is never imported, with nothing anywhere saying why.

    Defining it in SABnzbd is still worth doing if you want the download to land
    in a folder of its own or run a post-processing script. ROMarr does not need
    it either way: it takes the finished path from SABnzbd's own `storage`
    field rather than assuming where the category put it.
    """
    return env.get(f"{client}_CATEGORY") or DEFAULT_CATEGORY


# QueueItem is defined in .store, beside the other things that survive a
# restart, and re-exported here because that is where callers have always
# imported it from.


#: How deep the DAT scan walks, and how many directory entries it will look at
#: before giving up.
#:
#: `reload_dats` used to do `root.rglob("*.dat")` over whatever DAT_PATH named.
#: Pointed at a real library that is the whole library: on a live install with
#: ~58 platforms on a network mount the walk had not finished after ten
#: minutes, so setting DAT_PATH to the obvious place -- the directory the ROMs
#: and their datfiles are both in -- made ROMarr appear to hang at startup.
#:
#: DATs sit at the top of a DAT directory, or one level down beside the
#: platform they describe. Three levels covers both with room to spare, and the
#: entry cap stops a pathological tree regardless of depth.
DAT_SCAN_DEPTH = 3
DAT_SCAN_MAX_ENTRIES = 40_000

#: Directory names never worth descending into looking for a DAT. These are
#: where the volume of files actually is.
_DAT_SKIP_DIRS = frozenset({
    ".git", ".svn", "node_modules", "__pycache__", "@eaDir",
    "#recycle", "$RECYCLE.BIN", "System Volume Information",
    "saves", "savestates", "states", "media", "images", "videos",
    "manuals", "bios", "downloaded_media", "cache",
})


def _dat_version_key(version: str) -> tuple:
    """Order numeric version components numerically, including dotted dates."""
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold())
                 for part in re.split(r"(\d+)", version or "") if part)


def _find_dats(root: "Path") -> tuple[list["Path"], str]:
    """Candidate DAT files under `root`, without walking the world.

    Returns the paths and, when the scan stopped early, a sentence saying so --
    silence would leave an operator wondering why only some of their DATs
    loaded.

    Also finds .zip archives containing DAT files, since NoIntro distributes
    their DATs as ZIP files.
    """
    import os

    found: list[Path] = []
    seen = 0
    root = Path(root)
    base_depth = len(root.parts)

    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        depth = len(here.parts) - base_depth
        if depth >= DAT_SCAN_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs
                       if d not in _DAT_SKIP_DIRS and not d.startswith(".")]
        for name in files:
            seen += 1
            if seen > DAT_SCAN_MAX_ENTRIES:
                return found, (
                    f"looked at {DAT_SCAN_MAX_ENTRIES:,} files under {root} "
                    f"and stopped. Point DAT_PATH at a directory holding only "
                    f"DATs, rather than at your ROM library.")
            lowered = name.lower()
            # gamelist.xml is EmulationStation's, one per platform directory,
            # and never a DAT. On a real library that is dozens of files opened
            # and rejected -- and on this one, dozens of permission-denied
            # warnings that look like a problem and are not.
            if lowered in ("gamelist.xml", "miximages.xml"):
                continue
            if lowered.endswith((".dat", ".xml", ".zip")):
                found.append(here / name)
    return sorted(found), ""




#: How a recovery kind is reported in `game_detail["result"]`.
RECOVERY_RESULT = {"reading": "reading", "library-removed": "source-unavailable",
                   "library-not-found": "source-unavailable",
                   "library-offline": "source-unavailable", "missing": "missing"}


def _read_failure(err: Exception) -> str:
    """Why a library read failed, in words that suggest a fix.

    "HTTPError" tells somebody nothing. A 401 or 403 from a library almost
    always means the credentials ROMarr holds are wrong or have expired, and
    saying so is the difference between a five-minute fix and an evening.
    """
    status = getattr(getattr(err, "response", None), "status_code", None)
    if status in (401, 403):
        return (f"credentials rejected (HTTP {status}). Check the username, "
                f"password or API key on this library.")
    if status:
        return f"HTTP {status} from the library server."
    if isinstance(err, FolderScanError):
        failures = err.folder_failures
        return (f"Library read incomplete: {len(failures)} filesystem errors "
                f"({', '.join(sorted(set(failures)))}). Readable games remain available. "
                "Check the mount and read permissions, then retry.")
    if isinstance(err, BlockingIOError):
        return ("Storage is temporarily busy after bounded retries. Check the NAS "
                "mount and Docker file sharing, then retry the library refresh.")
    if isinstance(err, PermissionError):
        return "Library access denied. Check the container's mount and read permissions."
    if isinstance(err, FileNotFoundError):
        return "Library folder is missing. Check that the NAS is mounted inside the container."
    return err.__class__.__name__



def _claimants(filename: str) -> list[str]:
    """Every platform that claims this file's extension."""
    suffix = pathlib.PurePath(str(filename)).suffix.lower()
    if not suffix:
        return []
    return [p.slug for p in PLATFORMS if suffix in p.extensions]


#: Pairs the header genuinely cannot separate, so a difference between them is
#: not evidence of anything. Mirrors the rule in sniff.disagrees_with; kept
#: here too because this decides whether to *correct* rather than warn.
_FAMILIES = (("sms", "gamegear"), ("gb", "gbc"), ("nes", "famicom", "fds"),
             ("snes", "sfam"), ("neo-geo-pocket", "neo-geo-pocket-color"),
             ("wonderswan", "wonderswan-color"))


def _same_family(a: str, b: str) -> bool:
    return any(a in family and b in family for family in _FAMILIES)

def _archive_tool_path() -> str:
    """The libarchive bsdtar ROMarr found, or an empty string."""
    try:
        from .library import bsdtar_path
        return bsdtar_path() or ""
    except Exception:  # noqa: BLE001
        return ""


_WORD = re.compile(r"[a-z0-9]+")


def _title_key(value: str) -> str:
    """Normalise a title to lowercase alphanumeric words for comparison.

    Keeping tokens separate makes sequel numbers distinct (for example, 3 is
    not part of 3D).
    """
    return " ".join(_WORD.findall(str(value or "").lower()))



def _fulfil_identities(name: str, outcomes) -> set[str]:
    """Return raw names for the completed download and verified import.

    Keep separators so matching can distinguish a delimited subtitle from a
    sequel number.
    """
    identities = {str(name or "")}
    for outcome in outcomes or []:
        if not getattr(outcome, "ok", False):
            continue
        verification = getattr(outcome, "verification", None)
        game = getattr(verification, "game", "") or ""
        if game:
            identities.add(str(game))
        dest = getattr(outcome, "destination", None)
        if dest is not None:
            destination_name = dest.name if dest.is_dir() else dest.stem
            identities.add(str(destination_name))
    return identities



_REGION_TAG = re.compile(r"\([^)]*\)")
_TITLE_STOPWORDS = {"the"}


def _significant_tokens(title: str) -> list[str]:
    """Meaningful words of a title: region/lang tags stripped, stopwords out."""
    cleaned = _REGION_TAG.sub(" ", title or "")
    return [t for t in re.findall(r"[a-z0-9]+", cleaned.lower())
            if t not in _TITLE_STOPWORDS]


def _subtitle_prefix_matches(short_title: str, full_title: str) -> bool:
    """Match a short title only when the full name marks a subtitle boundary.

    An ordinary following word can be a sequel marker (World 2), so a
    whole-word substring alone is not enough to clear a Wanted entry.
    """
    short_key = _title_key(_REGION_TAG.sub(" ", short_title or ""))
    if len(_significant_tokens(short_title)) < 2:
        return False
    cleaned = _REGION_TAG.sub(" ", full_title or "").strip()
    parts = re.split(r"\s+[-–—]\s+|:\s+", cleaned, maxsplit=1)
    if len(parts) != 2 or _title_key(parts[0]) != short_key:
        return False
    suffix = _title_key(parts[1]).split()
    return bool(suffix) and not suffix[0].isdigit()


def _titles_are_same(title_a: str, title_b: str) -> bool:
    """Compare game titles without treating a sequel or series name as its game.

    Region tags and punctuation do not matter. Short catalog names may match a
    longer DAT name when a dash or colon explicitly starts a subtitle, while
    reordered aliases require the same significant words on both sides.
    """
    a = _title_key(_REGION_TAG.sub(" ", title_a or ""))
    b = _title_key(_REGION_TAG.sub(" ", title_b or ""))
    if not a or not b:
        return False
    if a == b:
        return True
    if (_subtitle_prefix_matches(title_a, title_b)
            or _subtitle_prefix_matches(title_b, title_a)):
        return True
    return sorted(_significant_tokens(title_a)) == sorted(
        _significant_tokens(title_b))



class ProxyResponse(tuple):
    """3-tuple subclass holding response headers so callers can unpack as (code, ctype, raw) or inspect .headers."""
    headers: dict[str, str]

    def __new__(cls, code: int, ctype: str, raw: bytes, headers: dict | None = None):
        instance = super().__new__(cls, (code, ctype, raw))
        instance.headers = headers or {}
        return instance



def _identity_row(info) -> dict:
    """A provider's GameInfo as the identity stored beside a game (#247, #542)."""
    return {
        "title": info.title, "summary": info.summary,
        "released": info.released, "rating": info.rating,
        "genres": list(info.genres), "cover_url": info.cover_url,
        "developer": info.developer, "screenshot_url": info.screenshot_url,
        "marquee_url": info.marquee_url,
        "source": info.source, "matched_by": info.matched_by,
        "identified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _verification_note(verdict) -> str:
    """" — unverified: ..." for an import the DAT did not confirm, else "".

    Carried on the History event and the queue row so an unverified import
    is visible as state, not only in a notification body (#505).
    """
    status = getattr(verdict, "status", "")
    if status == "verified" or not status:
        return ""
    if status == "bad-dump":
        return " — bad dump per the loaded DAT"
    return " — unverified: not in any loaded DAT"


class ROMarr:
    """The service. Holds config, clients, and the in-flight queue."""

    QUEUE_PROBE_TIMEOUT = 5.0


    SOUNDTRACK_CATEGORY = "romarr-soundtracks"

    def _soundtrack_libraries(self):
        """Return stable source identities without exposing saved credentials."""
        import hashlib
        result = []
        for cfg, backend in self.game_libraries:
            if not isinstance(backend, Romm):
                continue
            origin = soundtracks_mod.library_origin(cfg.get("url") or "")
            identity = str(cfg.get("romarr_id") or cfg.get("id") or cfg.get("name") or "library")
            scope = hashlib.sha256((origin + "\n" + identity).encode()).hexdigest()[:24]
            result.append((scope, cfg, backend, origin))
        return result

    def _soundtrack_library(self, scope=""):
        """Require a specific source when more than one RomM is configured."""
        choices = self._soundtrack_libraries()
        if scope:
            choices = [row for row in choices if row[0] == scope]
        if not choices:
            raise ValueError("Choose a configured RomM library")
        if len(choices) != 1:
            raise ValueError("Choose a library explicitly; game ids are local to each RomM server")
        return choices[0]

    def soundtrack_store(self, scope=""):
        """Partition every journal, watch and job by its configured library identity."""
        scope, cfg, backend, origin = self._soundtrack_library(scope)
        with self._lock:
            stores = self.__dict__.setdefault("_soundtrack_stores", {})
            if scope not in stores:
                data = soundtracks_mod.db_path_for(self._env.get("ROMARR_DATA", "/opt/romarr/romarr.json"))
                # Never adopt an unscoped legacy journal: its ownership is unprovable.
                stores[scope] = soundtracks_mod.Soundtracks(data.with_name(data.stem + "-" + scope + data.suffix), scope=origin)
            return stores[scope]

    def _soundtrack_api(self, cfg, backend):
        """Apply the operator's existing scan policy to every staged audio upload."""
        def scan_audio(path):
            try:
                findings, _ = scanners.scan(self.store.settings, self._env, Path(path))
            except scanners.ScanUnavailable as exc:
                raise ValueError("Configured scanner could not verify the soundtrack") from exc
            if findings:
                raise ValueError("Configured scanner refused the soundtrack upload")
        return soundtracks_mod.RommApi(cfg.get("url") or "", backend.write_token, before_upload=scan_audio)

    def _soundtrack_target(self, game_id):
        """Resolve scope:game-id selectors; ambiguous unqualified ids fail closed."""
        selector = str(game_id or "").strip()
        scope, sep, numeric = selector.partition(":")
        if not sep:
            numeric, scope = selector, ""
        if not numeric.isdigit() or len(numeric) > 20:
            raise ValueError("Choose a RomM game id")
        library, _, _ = self._library_cache
        if not self._soundtrack_libraries():
            raise RuntimeError("Soundtracks need a RomM library, and none is configured")
        candidates = []
        for token, cfg, backend, origin in self._soundtrack_libraries():
            if scope and token != scope:
                continue
            name = cfg.get("name") or getattr(backend, "name", "library")
            for row in library or []:
                if str(getattr(row, "id", "")) != numeric:
                    continue
                source = getattr(row, "source", "")
                if source != name and (source or len(self._soundtrack_libraries()) != 1):
                    continue
                candidates.append((token, cfg, backend, row))
        if not candidates:
            raise LookupError("That game is not in the selected RomM library")
        if len(candidates) != 1:
            raise ValueError("Choose a library explicitly; this game id is ambiguous")
        token, cfg, backend, row = candidates[0]
        game = {"id": numeric, "name": row.name, "platform_slug": (getattr(row, "platform_slug", "") or (resolve(row.platform).slug if resolve(row.platform) else "")),
                "platform_name": str(getattr(row, "platform", "") or ""), "library_scope": token,
                "selector": token + ":" + numeric}
        return game, self._soundtrack_api(cfg, backend)

    def soundtrack_targets(self, query="", scope=""):
        """List explicit game/source selectors for the soundtrack picker."""
        library, _, _ = self._library_cache
        query = str(query or "").strip().casefold()[:200]
        libraries, games, total = [], [], 0
        for token, cfg, backend, origin in self._soundtrack_libraries():
            name = cfg.get("name") or getattr(backend, "name", "library")
            libraries.append({"id": token, "name": name})
            if scope and token != scope:
                continue
            for row in library or []:
                if not str(getattr(row, "id", "")).isdigit():
                    continue
                if getattr(row, "source", "") != name and (getattr(row, "source", "") or len(self._soundtrack_libraries()) != 1):
                    continue
                if query not in str(row.name).casefold():
                    continue
                total += 1
                if len(games) >= 500:
                    continue
                games.append({"id": token + ":" + str(row.id), "library": token,
                              "name": row.name, "platform": (getattr(row, "platform_slug", "") or (resolve(row.platform).slug if resolve(row.platform) else ""))})
        return {"libraries": libraries, "games": games, "total": total, "truncated": total > len(games)}

    def soundtrack_jobs(self):
        """Expose bounded active/history jobs with their source identity."""
        stores = self.__dict__.get("_soundtrack_stores", {})
        return {"items": [{**job, "library": scope} for scope, store in list(stores.items()) for job in store.jobs()]}

    def soundtrack_sources(self) -> tuple[str, ...]:
        raw = str(self.store.settings.get("soundtrack_sources", "zophar,archive"))
        return tuple(x.strip() for x in raw.split(",") if x.strip() in ("zophar", "archive"))

    def soundtrack_game(self, game_id: str) -> dict:
        game, api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).status(game, api)

    def soundtrack_search(self, game_id: str, term: str = "") -> dict:
        game, _api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).search(game, self.soundtrack_sources(), term)

    def _soundtracks_watching(self):
        for scope, *_ in self._soundtrack_libraries():
            data = soundtracks_mod.db_path_for(self._env.get("ROMARR_DATA", "/opt/romarr/romarr.json"))
            path = data.with_name(data.stem + "-" + scope + data.suffix)
            if path.exists() and self.soundtrack_store(scope).active_watches():
                return True
        return False

    def soundtrack_watch_tick(self):
        """Launch bounded client polls without blocking the shared scheduler.

        Each download client is polled by at most one worker, and that one
        poll serves every library watching the client. A client whose RPC
        stalls therefore holds one slot and only its own watches; healthy
        clients keep advancing on every tick.
        """
        maps = self.store.settings.get("remote_path_mappings")
        scopes = []
        for scope, *_ in self._soundtrack_libraries():
            store = self.soundtrack_store(scope)
            watches = store.active_watches()
            if watches:
                scopes.append((scope, store, {w.get("client_id") for w in watches}))
        queued = 0
        clients = list(self.clients)
        with self._lock:
            offset = self.__dict__.get("_soundtrack_watch_offset", 0) % max(1, len(clients))
            self._soundtrack_watch_offset = offset + 1
        for client in clients[offset:] + clients[:offset]:
            if not isinstance(client, (QBittorrent, Transmission)):
                continue
            client_id = str(getattr(client, "romarr_id", "") or getattr(client, "name", ""))
            mine = [(scope, store) for scope, store, ids in scopes if client_id in ids]
            if not mine:
                continue
            with self._lock:
                running = self.__dict__.setdefault("_soundtrack_watch_running", set())
                if client_id in running or len(running) >= 8:
                    continue
                running.add(client_id)

            def run(client=client, client_id=client_id, mine=mine):
                try:
                    torrents = (client.torrents(category=self.SOUNDTRACK_CATEGORY)
                                if isinstance(client, Transmission) else client.torrents())
                    polled_at = time.time()
                    rows = [row for row in torrents if row.get("category") == self.SOUNDTRACK_CATEGORY]
                    for scope, store in mine:
                        try:
                            store.process_watches(rows, lambda k, scope=scope: self._soundtrack_target(scope + ":" + k),
                                lambda path, c=client: str(map_remote_path(path, self._path_mappings_for(c, path))), client_id=client_id,
                                polled_at=polled_at)
                        except Exception as exc:
                            log.warning("Soundtrack watch failed: %s", type(exc).__name__)
                except Exception as exc:
                    log.warning("Soundtrack client watch failed: %s", type(exc).__name__)
                finally:
                    with self._lock:
                        self._soundtrack_watch_running.discard(client_id)
            threading.Thread(target=run, name="soundtrack-watch", daemon=True).start()
            queued += 1
        return f"{queued} soundtrack client watches queued"

    def soundtrack_watch_cancel(self, game_id: str) -> dict:
        game, _ = self._soundtrack_target(game_id)
        self.soundtrack_store(game["library_scope"]).cancel_watch(game["id"])
        return {"ok": True}

    def soundtrack_torrents(self, game_id: str, term: str = "") -> dict:
        """Indexer search with a hand-typed term. Results are unscored and never ROM-judged."""
        game, _api = self._soundtrack_target(game_id)
        term = (term or "").strip()[:200] or f"{game['name']} soundtrack"
        try:
            releases = self.prowlarr.search(term)
        except Exception as err:  # noqa: BLE001
            log.warning("Soundtrack torrent search failed: %s", type(err).__name__)
            return {"error": f"search failed: {type(err).__name__}", "term": term, "items": []}
        releases = sorted(releases, key=lambda r: -(getattr(r, "seeders", 0) or 0))[:50]
        held, items = {}, []
        for n, r in enumerate(releases):
            rid = f"s{abs(hash((term, r.title, r.size, r.indexer))):x}{n:02d}"
            held[rid] = r
            items.append({"id": rid, "title": r.title, "size": r.size, "seeders": r.seeders,
                          "indexer": r.indexer, "protocol": r.protocol,
                          "info_url": redact_query_credentials(str(getattr(r, "info_url", ""))), "grabbable": bool(r.download_url)})
        with self._lock:
            snd = self.__dict__.setdefault("_snd_torrents", {})
            snd[str(game_id)] = held
            while len(snd) > 8:
                snd.pop(next(iter(snd)))
        return {"term": term, "items": items}

    def soundtrack_torrent_grab(self, game_id: str, release_id: str) -> dict:
        """Keep torrent handoff and its watch atomic with source acquisition."""
        with self._collection_source_lock:
            return self._soundtrack_torrent_grab(game_id, release_id)

    def _soundtrack_torrent_grab(self, game_id: str, release_id: str) -> dict:
        """Hand a picked torrent to its client and persist a separate soundtrack watch."""
        game, _ = self._soundtrack_target(game_id)
        with self._lock:
            pick = (self.__dict__.get("_snd_torrents", {}).get(str(game_id)) or {}).get(release_id)
        if pick is None:
            return {"ok": False, "error": "that search has expired -- run it again"}
        if not pick.download_url:
            return {"ok": False, "error": "release offers no usable download link"}
        client = pick_client(pick.protocol, self.clients)
        if client is None:
            return {"ok": False, "error": f"no download client configured for {pick.protocol}"}
        if not isinstance(client, (QBittorrent, Transmission)):
            return {"ok": False, "error": "soundtrack torrents require qBittorrent or Transmission"}
        url = pick.download_url
        local_fetch = getattr(self.prowlarr, "is_prowlarr_download_url", None)
        cat = self.SOUNDTRACK_CATEGORY
        try:
            if callable(local_fetch) and local_fetch(url):
                torrent = self.prowlarr.fetch_torrent(url)
                ok = (client.add(torrent, category=cat) if isinstance(torrent, str)
                      else client.add_torrent_file(torrent, category=cat))
            else:
                ok = client.add(url, category=cat)
        except ProwlarrDownloadError as err:
            return {"ok": False, "error": str(err)}
        if not ok:
            return {"ok": False, "error": getattr(client, "last_error", "") or f"{client.name} rejected the release"}
        tag = ("transmission:" + client.last_job_id if isinstance(client, Transmission)
               and client.last_job_id else client.last_job_id.removeprefix("qbit-tag:"))
        if tag:
            self.soundtrack_store(game["library_scope"]).add_watch(game["id"], tag, pick.title, client_id=str(getattr(client, "romarr_id", "") or client.name))
        return {"ok": True, "release": pick.title, "client": client.name}

    def soundtrack_download(self, game_id: str, candidate: dict, fmt: str, force: bool = False) -> dict:
        game, api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).start_download(game, api, candidate, fmt, force=force)

    def soundtrack_dups(self, scope=""):
        return self.soundtrack_store(scope).dups()

    def soundtrack_dups_scan(self, scope=""):
        token, cfg, backend, origin = self._soundtrack_library(scope)
        return self.soundtrack_store(token).start_dup_scan(self._soundtrack_api(cfg, backend))

    def soundtrack_dups_merge(self, keep_id: str, drop_ids: list) -> dict:
        keep, api = self._soundtrack_target(keep_id)
        drops = [self._soundtrack_target(str(i))[0] for i in drop_ids]
        if any(d["library_scope"] != keep["library_scope"] for d in drops):
            raise ValueError("Cannot merge soundtracks across libraries")
        keep["name"] = keep["name"] or f"game {keep_id}"
        return self.soundtrack_store(keep["library_scope"]).start_merge(keep, drops, api)

    def soundtrack_dups_unmerge(self, game_id: str) -> dict:
        game, api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).start_unmerge(game, api)

    def music_library_root(self) -> str:
        return str(self.store.settings.get("music_library_root") or "").strip()

    def soundtrack_library_search(self, query: str) -> dict:
        root = self.music_library_root()
        if not root or not Path(root).is_dir():
            raise ValueError("Set an available music library folder in settings")
        root = str(Path(root).resolve(strict=True))
        now = time.monotonic()
        with self._lock:
            cached = self.__dict__.get("_soundtrack_album_cache")
        if cached and cached[0] == root and now - cached[1] < 120:
            albums = cached[2]
        else:
            albums = soundtracks_mod.scan_albums(root)
            with self._lock:
                self._soundtrack_album_cache = (root, now, albums)
        artists = sorted({album["id"].split("/")[0] for album in albums if "/" in album["id"]})
        return {"albums": soundtracks_mod.search_albums(albums, query), "total": len(albums),
                "artists": len(artists), "samples": artists[::max(1, len(artists) // 6)][:6]}

    def soundtrack_library_browse(self, rel: str) -> dict:
        if not self.music_library_root():
            raise ValueError("Set a music library folder in settings")
        return soundtracks_mod.browse_library(self.music_library_root(), rel)

    def soundtrack_library_add(self, game_id: str, album_id: str) -> dict:
        game, api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).start_album(game, api, self.music_library_root(), album_id)

    def soundtrack_undo(self, game_id: str) -> dict:
        game, api = self._soundtrack_target(game_id)
        return self.soundtrack_store(game["library_scope"]).undo(game, api)

    def __init__(self, env: dict[str, str] | None = None, *, defer_dats: bool = False):
        """Initialize the service state, download/library clients, and persistent store."""
        e = env if env is not None else os.environ
        # Kept so reload_libraries can seed from the environment on first run
        # without the caller having to hand it back in.
        self._env = e
        self.discord_bot = DiscordBot(self, e)
        self.prowlarr = Prowlarr(ProwlarrConfig(
            base_url=e.get("PROWLARR_URL", ""),
            api_key=e.get("PROWLARR_API_KEY", ""),
        ))
        self.qbit = QBittorrent(QbitConfig(
            base_url=e.get("QBITTORRENT_URL", ""),
            username=e.get("QBITTORRENT_USER", ""),
            password=e.get("QBITTORRENT_PASS", ""),
            api_key=e.get("QBITTORRENT_API_KEY", ""),
            category=category_for(e, "QBITTORRENT"),
        ))
        # Usenet is not an afterthought: Prowlarr indexes both protocols, and
        # accepting only torrents made every usenet indexer dead weight --
        # results scored fine and were then refused for having no magnet.
        self.sab = SABnzbd(SabConfig(
            base_url=e.get("SABNZBD_URL", ""),
            api_key=e.get("SABNZBD_API_KEY", ""),
            category=category_for(e, "SABNZBD"),
        ))
        self.nzbget = NZBGet(NzbgetConfig(
            base_url=e.get("NZBGET_URL", ""),
            username=e.get("NZBGET_USER", ""),
            password=e.get("NZBGET_PASS", ""),
            category=category_for(e, "NZBGET"),
        ))
        # Which game library this ROMarr feeds. RomM remains the default so an
        # install that predates the other backends keeps working untouched, and
        # the ROMM_* variables are still honoured for the same reason.
        # NOT self.library: that name is already the ROM directory Path, and
        # assigning both silently leaves whichever ran last -- the same
        # collision that forced library_view() to be renamed.
        self.lite_profile = lite_install(e)
        self.initial_library_kind = initial_library_kind(e)
        self.game_library = build_library(self.initial_library_kind, e)
        # Kept under the old name so the rest of the service, and anything that
        # already reads it, does not have to care which backend is attached.
        self.romm = self.game_library
        # Every configured library, as (stored config, live backend) pairs.
        # Built from the store by reload_libraries(); the environment seeds the
        # first entry. game_library and romm above stay pointed at the default
        # one, so every existing call site keeps working.
        self.game_libraries: list[tuple[dict, object]] = []
        # Built from stored configuration, seeded from the environment once.
        self.clients: list = []
        # Torznab/Newznab indexers queried directly, alongside Prowlarr.
        self.indexers: list = []
        # Where GG Requestz lives, so the status page can show the connection
        # the same way Seerr shows Radarr.
        self.ggrequestz_url = e.get("GGREQUESTZ_URL", "")
        # xREL.to scene release dates for Discover, fetched on demand and cached.
        self.scene_feed = SceneFeed()
        self.time_to_beat_cache = TimeToBeat()
        self.trending_mods_cache = nexus_mods.TrendingMods(VERSION)
        self.lancache_prefill = lancache.PrefillRunner()

        # Where ROMs are filed. LIBRARY_PATH is the name that matches a
        # pluggable library; ROMM_LIBRARY still works, the same way LIBRARY_URL
        # falls back to ROMM_URL, so no existing install has to be edited.
        self.library = Path(e.get("LIBRARY_PATH") or e.get("ROMM_LIBRARY", "/mnt/roms"))
        # Releases offered by a search, keyed by search then by release id, so
        # the Search page can grab one without ever being handed a download URL
        # carrying Prowlarr's API key.
        self._candidates: dict[str, dict] = {}
        self._lock = threading.Lock()
        # A manual check and the daily sweep must never overlap or auto-apply twice.
        self._update_check_lock = threading.Lock()
        self._update_worker_status_unverified = False
        self._last_preview_check_started_ns = -1
        self._lxc_update_offer = None
        # Preview validation can do network I/O before the detached worker claims ownership.
        self._preview_request_lock = threading.Lock()
        self._last_preview_request_id = ""
        self._preview_request_guard = uuid.uuid4().hex
        # First-run setup claims serialize here after pre-hashing so concurrent
        # claimants cannot both observe an unclaimed install and mint sessions.
        self._setup_lock = threading.Lock()
        # Git HEAD can move without restarting this service. Pin the source
        # actually running at service construction, not a later checkout HEAD.
        from . import nightly, selfupdate
        startup_install = selfupdate.detect()
        self._nightly_git_start_revision = (
            nightly.git_checkout_revision(startup_install)
            if startup_install.kind == "git" else "")
        self._installed_release_channel = release_controls.stage(
            release_controls.installed_release_version(INSTALLED_VERSION))
        self._collection_lock = threading.RLock()
        # One set pass at a time. The scheduler and the page's "Run next"
        # button both step batches; without this two passes could take the
        # same slice and request every title in it twice.
        self._collection_batch_lock = threading.RLock()
        self._probe_lock = threading.Lock()
        self._inflight_probes: dict[int, tuple[object, threading.Event, dict[str, object]]] = {}
        # Background sweeps overlap, and client I/O happens before the queue row
        # exists. Reserve a game during that gap, then let the queue row take
        # over after the handoff.
        self._automatic_grab_reservations: set[tuple[str, str]] = set()
        self._dat_reload_lock = threading.Lock()
        # DAT readiness. A server loads its DATs after it starts listening
        # (see serve()); until then readers wait, so no import is verified
        # against a half-loaded index. Set from the start in the synchronous
        # case, which is what every direct construction gets.
        self._dats = DatIndex()
        self._dats_ready = threading.Event()
        self._dats_ready.set()
        self._dats_loader_ident = None
        self._dats_constructor_ident = None
        self._deferred_dat_dir = ""
        # Bumped by every DAT selection that reaches the reload lock, so a
        # deferred startup load can tell it has been overtaken.
        self._dat_generation = 0
        self._titled_lock = threading.RLock()
        self._switch_lock = threading.Lock()
        self._switch_cache = None
        # Coordinates provider writes, reloads and revision-bearing reads.
        self._metadata_lock = threading.RLock()
        self._collection_source_lock = threading.RLock()
        self._mdm_lock = threading.Lock()
        self._list_sync_lock = threading.Lock()
        # Lets a configuration change wake the background refresh instead of
        # waiting out its interval. Created before reload_libraries, which sets
        # it.
        self._refresh_now = threading.Event()
        self._started = time.monotonic()

        # History, Wanted and settings survive a restart. Without this a restart
        # lost everything you had asked for, which is the difference between a
        # tool and a demo.
        from .state_db import from_env as database_from_env
        self.store = Store(e.get("ROMARR_DATA", "/opt/romarr/romarr.json"),
                           database=database_from_env(e))
        try:
            self.configure_shared_cache()
        except Exception:  # noqa: BLE001 - a bad Redis address must not stop startup
            log.warning("Shared cache: Redis settings could not be applied; using memory")
        self.free_game_collector = FreeGameCollector(
            region=e.get("ROMARR_GIVEAWAY_COUNTRY", "US"), store=self.store)
        self._remember_collection_owners()
        # A library path saved through the UI has to win over the environment,
        # or the setting is one you can change but not apply. A *default* must
        # not, which is why the stored default is empty: otherwise it outranks
        # the environment on a fresh install and LIBRARY_PATH does nothing.
        saved = self.store.settings.get("library_path")
        if saved:
            self.library = Path(saved)
        else:
            # Record what the environment decided, so the Settings page shows
            # the path ROMs are actually filed into rather than a blank field.
            self.store.update_settings({"library_path": str(self.library)})

        # Shown on the General page so an operator can see what is wired up
        # without opening a shell. URLs only -- never a credential.
        self.store.settings["_prowlarr_url"] = e.get("PROWLARR_URL", "")
        self.store.settings["_qbit_url"] = e.get("QBITTORRENT_URL", "")
        self.store.settings["_romm_url"] = e.get("ROMM_URL", "")
        hub.configure_flaresolverr(
            str(self.store.settings.get("flaresolverr_url")
                or e.get("ROM_HUB_FLARESOLVERR_URL", "") or "")
        )
        hub.configure_github_token(
            str(self.store.settings.get("_github_token")
                or e.get("ROM_HUB_GITHUB_TOKEN", "") or "")
        )

        # The headless RetroArch stream server, if the operator runs one. It is
        # what plays the machines EmulatorJS has no core for -- PS2, GameCube,
        # Wii, Dreamcast, 3DS -- so whether one is configured changes the
        # honest answer to "will this play", and nothing else here.
        #
        # Optional by design: ROMarr must work identically without it, minus
        # the routes only it can offer.
        stream_url = e.get("STREAM_SERVER_URL", "")
        self.store.settings["_stream_url"] = stream_url
        self.retroarch = StreamServer(stream_url) if stream_url else None

        # A Moonlight host -- Wolf, Sunshine or Steam Headless -- if the
        # operator runs one. The same idea as the stream server and a much
        # weaker source: it renders somewhere else and sends video, but it is
        # a desktop rather than a platform router, so it can only be *asked*
        # what applications it has and never what those applications open.
        # `playability.MoonlightHost` is where that limit is spelled out.
        #
        # Host and kind only. The credential that reads Sunshine's app list is
        # read from the environment and never written to the store, for the
        # same reason ROMARR_API_KEY is not: a secret from outside must not
        # end up in a file that gets backed up.
        moonlight_host = e.get("MOONLIGHT_HOST", "")
        self.store.settings["_moonlight_host"] = moonlight_host
        self.store.settings["_moonlight_kind"] = e.get("MOONLIGHT_KIND", WOLF)
        self.moonlight = MoonlightHost(
            moonlight_host,
            kind=e.get("MOONLIGHT_KIND", WOLF),
            username=e.get("MOONLIGHT_USER", ""),
            password=e.get("MOONLIGHT_PASS", ""),
            socket_path=e.get("WOLF_SOCKET_PATH", ""),
            api_url=e.get("WOLF_API_URL", ""),
            desktop_url=e.get("STEAM_HEADLESS_URL", ""),
        ) if moonlight_host else None

        # Real RetroArch, as opposed to a custom HTTP server in front of one.
        # The Network Control Interface is a UDP socket -- 55355 by default,
        # off unless `network_cmd_enable = "true"` -- that answers VERSION,
        # GET_STATUS and GET_CONFIG_PARAM and nothing ROMarr would send
        # anyway (the client is read-only by allowlist, see
        # `playability.RetroArchNCI`). It reports what is playing, never
        # which cores are installed, so it grants a stream route to exactly
        # one platform at a time: the one whose game is loaded right now.
        # Weak on its own, and still worth wiring, because for that platform
        # the evidence is a running core rather than a guess.
        nci_host = e.get("RETROARCH_NCI_HOST", "")
        try:
            nci_port = int(e.get("RETROARCH_NCI_PORT", "") or NCI_DEFAULT_PORT)
        except ValueError:
            nci_port = NCI_DEFAULT_PORT
        self.store.settings["_retroarch_nci"] = (
            f"{nci_host}:{nci_port}" if nci_host else "")
        self.retroarch_nci = RetroArchNCI(nci_host, port=nci_port) \
            if nci_host else None

        # All the stream tiers behind the single slot `routes_for` takes. The
        # HTTP stream server goes first because it knows which cores it has,
        # then real RetroArch's NCI -- which knows what is *loaded*, a proof
        # for one platform -- and last the Moonlight host, which is inferring
        # from application names. Confidence order, so an inferred answer
        # never displaces a known one.
        self.stream = (StreamSources(self.retroarch, self.retroarch_nci,
                                     self.moonlight)
                       if (self.retroarch or self.retroarch_nci
                           or self.moonlight) else None)

        # Which browser players this install offers, and in what order. All
        # four unless the operator says otherwise -- see PlayerPolicy for why
        # an unset variable means "all" and `none` means none.
        #
        # Turning one off is a real decision rather than a preference: an
        # install whose library server runs with DISABLE_RUFFLE_RS set turns
        # Ruffle off here so ROMarr stops promising a button that will not be
        # there, and an install that would rather its users did not leave for
        # Archive.org turns Emularity off.
        self.players = PlayerPolicy.from_env(e)
        self.store.settings["_players"] = ",".join(self.players.order)

        # Authentication, on unless deliberately turned off.
        #
        # The key is generated and stored on first run rather than left blank,
        # because an install that is open until somebody reads the
        # documentation is an open install. It is kept under a leading
        # underscore so `safe_settings` never has to learn about it -- that
        # method masks known credential shapes, and a key it had not been told
        # about would have gone straight into the browser.
        supplied_key = e.get("ROMARR_API_KEY", "")
        api_key = supplied_key or self.store.settings.get("_api_key", "")
        generated = not api_key
        if generated:
            api_key = new_api_key()
        if supplied_key:
            # An operator-supplied key belongs to the environment and is not
            # copied into the state file. Persisting it would put a secret
            # from outside into a file that gets backed up, and would make
            # removing the variable a no-op because the stored copy would take
            # over -- which is not what unsetting something means.
            self.store.settings.pop("_api_key", None)
        else:
            self.store.settings["_api_key"] = api_key
            if generated:
                # Written now rather than left for whatever saves next. A
                # generated key that only ever exists in memory is a different
                # key after every restart, so every script authenticating with
                # it breaks and the value shown under Settings is one nobody
                # can rely on. Found on a live install whose store file was a
                # week older than the running process.
                self.store.save()
        mode = e.get("ROMARR_AUTH", "").strip().lower()
        self.auth = Auth(
            api_key=api_key,
            password_hash=self.store.settings.get("_password_hash", ""),
            enabled=mode != AUTH_DISABLED,
        )

        # A password handed in by the environment claims the install before it
        # ever serves a request, which is what a container template should do:
        # no open window at all, and no setup screen for the operator to find.
        env_password = e.get("ROMARR_PASSWORD", "")
        if env_password and not self.store.settings.get("_password_hash"):
            self.store.settings["_password_hash"] = \
                self.auth.hash_password(env_password)
            self.auth.password_hash = self.store.settings["_password_hash"]
            log.info("password set from ROMARR_PASSWORD")

        # "Claimed" means somebody can actually get in: a password exists, or
        # the operator supplied the key themselves and therefore has it. A key
        # ROMarr generated for itself is not a credential anybody holds, so an
        # install with only that is unclaimed and shows the setup screen.
        #
        # This is the whole of issue #8. Authentication was correct and the
        # browser had no way through it, so the UI rendered and then 401'd on
        # every request, while the log pointed at a Settings page that was
        # itself behind the gate.
        self.claimed = bool(self.store.settings.get("_password_hash")
                            or supplied_key)
        if self.auth.enabled and not self.claimed:
            log.warning(
                "ROMarr is unclaimed: the first visitor to the web UI sets the "
                "password. Set ROMARR_PASSWORD (or ROMARR_API_KEY) in the "
                "environment to claim it before it starts.")
        self.auth.totp = Totp(
            secret=self.store.settings.get("_totp_secret", ""),
            backup=self.store.settings.get("_totp_backup", []) or [],
        )

        # Single sign-on, when a proxy in front is the authority.
        #
        # This is what `ROMARR_AUTH=disabled` should have been. That setting
        # is honest about what it does -- ROMarr stops checking anything, so
        # any request reaching the port is in, including one that bypassed the
        # proxy entirely. Forward mode keeps the proxy as the authority but
        # verifies the request came *through* it, learns who the user is, and
        # can require a group.
        self.limiter = RateLimiter()
        # The environment seeds a new install. An explicit saved selection
        # (including the Setup Guide) must survive the next restart.
        dat_dir = self.store.settings.get("dat_path", "") or e.get("DAT_PATH", "")
        if defer_dats and dat_dir:
            # Parsing a large DAT collection takes minutes; the web UI and
            # /api/health must not wait for it. load_dats_in_background()
            # does the work once the server is listening.
            self._deferred_dat_dir = dat_dir
            # Any selection published after this point wins over the load.
            self._deferred_dat_generation = self._dat_generation
            self._dats_constructor_ident = threading.get_ident()
            self._dats_ready.clear()
        else:
            self.reload_dats(dat_dir)
        self.reload_metadata()
        self.reload_policy()
        self.sso = None
        if mode == "forward":
            self.sso = ForwardAuth(
                provider=e.get("ROMARR_SSO_PROVIDER", "authentik"),
                trusted_proxies=[p.strip() for p
                                 in e.get("ROMARR_TRUSTED_PROXIES", "").split(",")
                                 if p.strip()],
                user_header=e.get("ROMARR_SSO_USER_HEADER", ""),
                groups_header=e.get("ROMARR_SSO_GROUPS_HEADER", ""),
                required_group=e.get("ROMARR_SSO_GROUP", ""),
            )
            if not self.sso.trusted_proxies:
                log.error(
                    "ROMARR_AUTH=forward with no ROMARR_TRUSTED_PROXIES: every "
                    "request will be refused. Set it to the proxy's address, "
                    "e.g. 192.168.0.0/24")
        # OIDC sign-in (Authentik or any IdP). Independent of forward mode:
        # this is ROMarr being the relying party itself, so it works on a
        # directly-reachable install with no proxy in front.
        self.oidc = None
        self.reload_oidc()

        self._seed_from_env(e)
        self.reload_clients()
        self.reload_libraries()

        # The library count is refreshed off the request path entirely.
        # `None` means "not known yet", which the UI shows as a dash -- an
        # honest answer, where 0 would be a claim that the library is empty.
        self._count_cache: tuple[int | None, float] = (None, 0.0)
        #: The same number, split into the two categories it was hiding:
        #: files on disk here versus rows the library server holds for things
        #: that stream from somewhere else. `None` for either means the
        #: backend could not separate them -- see libraries.library_counts.
        self._count_split: dict = {"total": None, "on_disk": None,
                                   "catalogued": None}
        #: label -> why the last read of that library failed, or absent.
        self._library_reasons: dict[str, str] = {}
        # The library itself is cached the same way, and for a stronger reason:
        # RomM's /api/roms is contended on a large library -- other clients
        # polling it hold the database for minutes at a time -- so a request
        # that waits its turn is a page that never paints. Fetched here,
        # retried until it lands, then served from memory.
        self._library_scan: dict = {}
        self._library_cache: tuple[list | None, float, str] = (None, 0.0, "")
        self._count_thread = threading.Thread(target=self._refresh_counts, daemon=True)
        self._count_thread.start()

        # The live log: a ring buffer behind the Logs page. Attached to the
        # root logger so every module's lines land in it, exactly as they go
        # to stdout -- the page is a tail, not a second logging system.
        # One-shot tokens for the Steam OpenID return leg. The session
        # cookie is SameSite=Strict, so Steam's cross-site redirect back
        # arrives without it; this is the credential that replaces it.
        from .connect import StateStore
        self.connect_states = StateStore()

        # Peering: the trust model, the catalogue projection, and the HTTP
        # surface two servers talk over.
        from .federation import Federation
        self.federation = Federation(
            name=e.get("ROMARR_PEER_NAME", "ROMarr"),
            url=e.get("ROMARR_PUBLIC_URL",
                      self.store.settings.get("public_url", "")))
        # Under a leading underscore: peer tokens are credentials, and that
        # prefix is what keeps them structurally outside safe_settings rather
        # than relying on a list somebody has to remember to update.
        restored = self.federation.restore(
            self.store.settings.get("_peers") or [])
        if restored:
            log.info("restored %d peer relationship(s)", restored)

        # What netplay is judged on. Kept beside the data file rather than
        # inside it: the index is one entry per ROM, and romarr.json is
        # rewritten on every recorded event.
        from .hashes import HashIndex
        self.hashes = HashIndex(
            Path(e.get("ROMARR_DATA", "/opt/romarr/romarr.json"))
            .with_name("romarr-hashes.json"))
        self.hashes.load()
        from .netplay_invites import NetplayInviteStore
        self.netplay_invites = NetplayInviteStore(Path(self.store.path).parent / "netplay_invites.json")
        if len(self.hashes):
            log.info("hash index: %d dump(s) known to netplay", len(self.hashes))

        #: peer_id -> (rows, fetched_at). A friend's shelf, so browsing and
        #: filtering it does not bill their server per keystroke.
        self._friend_shelves: dict[str, tuple[list, float]] = {}
        # What each peer may see, projected once per library read: a friend
        # pages through it 5,000 rows a request, and re-filtering the whole
        # library for every page was ~17 full passes over 83k games.
        self._peer_projections: dict[str, tuple[tuple, list[dict], list]] = {}

        #: (path, archive_is_the_rom, size, mtime_ns, ctime_ns) -> tuple of
        #: streamed member hash dicts for reconcile_platform (#161).
        self._reconcile_hash_cache: OrderedDict[
            tuple[str, bool, int, int, int], tuple[dict, ...]] = OrderedDict()
        self._reconcile_cache_lock = threading.Lock()
        # Only completed audit results can inform the planner. Recheck a
        # file's stamp and match its ROM hashes against the selected DAT.
        self._archive_audit_hashes: dict[str, dict[Path, tuple[tuple[int, ...], tuple[dict, ...]]]] = {}

        self.logring = LogRing()
        logging.getLogger().addHandler(self.logring.handler())

        # The clock. Until this existed, "Import completed downloads
        # automatically" was a checkbox nothing read, and the Wanted list was
        # only ever searched when somebody pressed the button. Intervals are
        # read from settings at every tick, so changing one applies without a
        # restart; setting one to zero turns the job off.
        def _minutes(key: str, *, gate: str = "") -> object:
            def read() -> float:
                if gate and not self.store.settings.get(gate, True):
                    return 0
                return float(self.store.settings.get(key) or 0) * 60
            return read

        def _hours(key: str) -> object:
            def read() -> float:
                return float(self.store.settings.get(key) or 0) * 3600
            return read

        # Cloud storage (romarr/cloud_storage.py, cloud_jobs.py). Built here so
        # file-host accounts are registered for grabs before anyone opens the
        # page; rclone itself starts only on first use.
        from .cloud_storage import CloudStorage
        from .cloud_jobs import CloudJobs
        self.cloud = CloudStorage(self)
        self.cloud_jobs = CloudJobs(self.cloud, self)
        import atexit
        atexit.register(self._cloud_close)
        try:
            self.cloud_jobs.automount()
        except Exception:                          # noqa: BLE001 - never fatal
            log.warning("cloud automount did not start", exc_info=True)

        self._active_switch_compression: set[str] = set()
        self._switch_reconcile_offset = 0
        self._switch_reconcile_thread: threading.Thread | None = None
        self.scheduler = Scheduler()
        self.scheduler.add("SoundtrackTorrents", "Add finished soundtrack torrents to RomM",
                           lambda: 30 if self._soundtracks_watching() else 0,
                           self.soundtrack_watch_tick)
        self.scheduler.add(
            "ImportCompleted", "Import completed downloads",
            _minutes("auto_import_interval_minutes", gate="auto_import"),
            lambda: self._auto_import_summary())
        self.scheduler.add(
            "SwitchCompression", "Reconcile unfinished Switch compression",
            lambda: 60 if self.store.pending_switch_compression() else 0,
            self._schedule_switch_reconciliation)
        self.scheduler.add(
            "MissingGameSearch", "Search the Wanted list",
            _hours("search_missing_interval_hours"),
            lambda: self.search_missing(auto=True)["message"])
        self.scheduler.add(
            "RssSync", "Watch indexer feeds for wanted games",
            _minutes("rss_sync_interval_minutes"),
            self.rss_sync)
        # Often enough that a dead grab is replaced the same evening, rarely
        # enough that the replacement searches it triggers are not a hammering.
        self.scheduler.add(
            "FailedDownloads", "Retire dead downloads and grab a replacement",
            lambda: (900 if self.store.settings.get(
                "blocklist_failed_downloads", True) else 0),
            lambda: self.retire_dead_downloads()["message"])
        # A set queued on the Collections page used to sit at 0% until someone
        # pressed "Run next" for every slice -- 380 presses for a 1,900-title
        # set. One slice per interval keeps the original promise (a set is
        # not more important than the indexers' other traffic) without
        # needing a person at the keyboard. Off when nothing is queued.
        self.scheduler.add(
            "CollectionSets", "Work through queued collection sets",
            lambda: (60 * self._collection_interval_minutes()
                     if self._collection_batches_active() else 0),
            lambda: self.collection_tick()["message"])
        self.scheduler.add(
            "CloudJobs", "Run scheduled cloud storage jobs",
            lambda: 60 if self.cloud_jobs.scheduled() else 0,
            lambda: self.cloud_jobs.tick())
        self.scheduler.add(
            "ListSync", "Sync import lists into Wanted",
            _hours("list_sync_interval_hours"),
            lambda: self.list_sync()["message"])
        self.scheduler.add(
            "FreeGameCollector", "Record current game giveaways",
            lambda: 1800, self._collect_free_games)
        self.scheduler.add(
            "UpdateCheck", "Check github.com for a newer ROMarr",
            lambda: 86400 if self.store.settings.get("update_check", True) else 0,
            self._scheduled_update_check)
        self.scheduler.add(
            "PluginUpdateCheck", "Check for ROM Hub plugin updates",
            lambda: 86400, self._scheduled_plugin_update_check)
        # Plugins update on the same daily clock, gated by their own setting:
        # each re-installs from the source its registry entry recorded, so
        # "latest from GitHub" is the Hub's own install path, not a git
        # command this process invents.
        self.scheduler.add(
            "PluginUpdate", "Update ROM Hub plugins from their sources",
            lambda: (86400 if self.store.settings.get(
                "auto_update_plugins", False) else 0),
            lambda: (self.update_plugins()["message"]
                     if self.store.settings.get("auto_update_plugins", False)
                     else "Automatic plugin updates are off"))
        # Netplay is useless without hashes, and a shelf this size takes
        # minutes to read. Nobody should have to know that, or press a
        # button for it, so it runs daily and once at startup.
        self.scheduler.add(
            "HashIndex", "Read ROM hashes from the library for netplay",
            lambda: 86400 if self.store.settings.get("hash_index", True) else 0,
            lambda: self.start_hash_seed(quiet=True).get("detail", ""))
        # Saves follow you between devices: every 15 minutes, only once save
        # sync is switched on for this device.
        self.scheduler.add(
            "SaveSync", "Sync game saves with linked devices and RomM",
            lambda: 900 if self.store.settings.get("save_sync_enabled") else 0,
            self._save_sync_summary)
        self.scheduler.add(
            "LanCachePrefill", "Prefill configured LanCache providers",
            _hours(lancache.SCHEDULE_KEY),
            self._scheduled_lancache_prefill)
        self.scheduler.start()

        # The scheduler does not fire a daily job until a day has passed, so
        # a fresh install would have no hashes for 24 hours and every netplay
        # offer would come back "missing" with nothing to explain why. Kick
        # it once here instead.
        try:
            client = getattr(self, "game_library", None)
            if (self.store.settings.get("hash_index", True)
                    and hasattr(client, "hashes")):
                self.start_hash_seed(quiet=True)
        except Exception:                          # noqa: BLE001 - never fatal
            log.debug("startup hash seed did not start", exc_info=True)

    def _collect_free_games(self) -> str:
        """Run the giveaway collector even when nobody has opened Lists."""
        offers = self.free_game_collector.view()
        return offers["error"] or f"{len(offers['items'])} active and {len(offers['upcoming'])} upcoming"

    def _refresh_counts(self) -> None:
        """Keep the count and the library fresh without ever blocking a request.

        Backs off on failure rather than hammering a database that is already
        struggling -- retrying hard against a contended table is how one slow
        client becomes the reason nothing else can read either.
        """
        delay = 15
        while True:
            if not self.game_libraries:
                # Nothing configured. The shelf stays unknown rather than
                # becoming an empty list, because "no library is set up" and
                # "your library has no games in it" are different answers and
                # only one of them is actionable.
                cached, at, _ = self._library_cache
                self._library_cache = (cached, at, "no library configured")
                self._wait(self.COUNT_TTL)
                continue

            # Reading a whole library every five minutes was the background
            # cost of simply having ROMarr open: 76k RomM rows, or a walk of
            # every folder on a NAS, whether or not anything had changed. A
            # cheap change check now decides whether the read happens at all.
            fingerprint = self._library_fingerprint()
            if self._library_unchanged(fingerprint):
                self._library_scan = dict(self._library_scan, running=False,
                                          stage="unchanged",
                                          checked=time.monotonic())
                self._wait(self.COUNT_TTL)
                continue
            self._library_force = False

            self._library_scan = {"running": True, "started": time.monotonic(),
                                  "read": 0, "stage": "counting", "library": "",
                                  "limit_reached": False}
            ok, total, shelf, failures = True, 0, [], []
            # Set when a library's count failed and its read stopped at
            # LIBRARY_MAX: the rows read are then a lower bound, so the
            # total is published as unknown (a dash) rather than as a number.
            total_unknown = False
            # Accumulated beside the total, because the total on its own is
            # the bug: a library that catalogues streamed entries answers
            # `count()` with the two categories added together, and every
            # surface then showed that sum as "games". Summed across
            # backends, and abandoned entirely the moment one of them cannot
            # split -- a breakdown that silently drops a library is a worse
            # answer than no breakdown.
            on_disk: int | None = 0
            catalogued: int | None = 0
            # The authoritative platform list, straight from each backend.
            # Derived-from-the-cache chips are a prefix of the truth while
            # the walk runs, and a person looking for a platform the walk
            # has not reached concludes it is unsupported.
            server_platforms: dict[str, int] = {}
            for _cfg, backend in self.game_libraries:
                lister = getattr(backend, "platforms", None)
                if not callable(lister):
                    continue
                try:
                    for row in lister():
                        name = row.get("platform") or ""
                        if name:
                            server_platforms[name] = (
                                server_platforms.get(name, 0)
                                + int(row.get("count") or 0))
                except Exception as err:      # noqa: BLE001
                    log.warning("platform list unavailable from %s: %s",
                                getattr(backend, "name", backend),
                                err.__class__.__name__)
            if server_platforms:
                self._server_platforms = [
                    {"platform": name, "count": count}
                    for name, count in sorted(server_platforms.items(),
                                              key=lambda kv: (-kv[1], kv[0]))]
            # Per library, so the Libraries page can say which one is unhappy
            # and why. A joined string was enough for a log line and no use to
            # a row that has to render one server's state.
            reasons: dict[str, str] = {}
            # Every library is read, and one failing does not lose the others.
            # A single unreachable server used to be indistinguishable from an
            # empty shelf; now it is one named row that did not answer.
            multiple = len(self.game_libraries) > 1
            generation = getattr(self, "_library_generation", 0)
            for cfg, backend in self.game_libraries:
                label = cfg.get("name") or getattr(backend, "name", "library")
                library_id = str(cfg.get("id") or "")
                reason_key = library_id or label
                self._library_scan.update(library=label, stage="counting")
                streamer = getattr(backend, "iter_games", None)
                if callable(streamer):
                    # Folder backends can yield each file once. Counting then
                    # rewalking for every page is quadratic over a NAS tree.
                    from itertools import islice

                    self._library_scan["stage"] = "reading"
                    stream = None
                    try:
                        stream = iter(streamer(limit=self.LIBRARY_MAX))
                        read = 0
                        while read < self.LIBRARY_MAX:
                            batch = []
                            read_error = None
                            try:
                                # extend keeps items yielded before an error;
                                # constructing a list would discard that tail.
                                batch.extend(islice(stream, min(self.LIBRARY_PAGE,
                                                                self.LIBRARY_MAX - read)))
                            except Exception as err:
                                read_error = err
                            if batch:
                                shelf.extend(replace(g, source=label if multiple else g.source,
                                                     library_id=library_id) for g in batch)
                                read += len(batch)
                                total += len(batch)
                                if on_disk is not None:
                                    on_disk += len(batch)
                                self._library_scan["read"] = len(shelf)
                                self._count_split = {"total": total, "on_disk": on_disk,
                                                     "catalogued": catalogued}
                                self._publish_if_current(generation, shelf, "", partial=True)
                            if read_error is not None:
                                raise read_error
                            if not batch:
                                break
                        if read >= self.LIBRARY_MAX:
                            self._library_scan["limit_reached"] = True
                    except Exception as err:
                        ok = False
                        failures.append(f"{label}: {err.__class__.__name__}")
                        reasons[reason_key] = _read_failure(err)
                        log.warning("library refresh failed for %s: %s",
                                    label, err.__class__.__name__)
                    finally:
                        close = getattr(stream, "close", None)
                        if callable(close):
                            close()
                    continue
                count_failed = False
                try:
                    split = library_counts(backend)
                    total += int(split.get("total") or 0)
                    here, there = split.get("on_disk"), split.get("catalogued")
                    if here is None or there is None or on_disk is None:
                        on_disk = catalogued = None
                    else:
                        on_disk += int(here)
                        catalogued += int(there)
                    # Publish as soon as the server has answered, rather than
                    # after the shelf walk. The walk takes minutes on a large
                    # library, and until this moved the headline numbers fell
                    # back to the growing prefix of cached rows for all of it
                    # -- so a restart showed 60,000 games and climbing when
                    # the server could say 166,548 in three requests. All
                    # three still come from the same place, which is the
                    # property that stops them disagreeing.
                    self._count_split = {"total": total, "on_disk": on_disk,
                                         "catalogued": catalogued}
                except Exception as err:
                    # The count is a summary, not the read. A slow server-side
                    # count (issue #216: RomM's filtered total took 6-10 s on
                    # a 28k library) used to flag a read that went on to fetch
                    # every game as incomplete. Carry on with the paged read;
                    # if it finishes, its length is the total and the split
                    # is reported as unknown rather than guessed.
                    count_failed = True
                    on_disk = catalogued = None
                    log.warning("library count refresh failed for %s: %s; "
                                "using the games read as the total",
                                label, err.__class__.__name__)
                read_before = len(shelf)
                try:
                    # The WHOLE library, in pages, published progressively.
                    # This used to stop at one 200-row page, which made a
                    # 166,578-game install render as "about the first 100" --
                    # the grid was honest about exactly the slice it had and
                    # useless about the rest. Progressive publishing means
                    # the page improves while the fetch runs instead of
                    # showing a spinner for the minutes a big RomM takes.
                    offset = 0
                    self._library_scan["stage"] = "reading"
                    while offset < self.LIBRARY_MAX:
                        batch = backend.games(
                            limit=min(self.LIBRARY_PAGE, self.LIBRARY_MAX - offset),
                            offset=offset, timeout=backend.BACKGROUND_TIMEOUT)
                        if not batch:
                            break
                        shelf.extend(
                            replace(g, source=label if multiple else g.source,
                                    library_id=library_id) for g in batch)
                        offset += len(batch)
                        self._library_scan["read"] = len(shelf)
                        self._publish_if_current(generation, shelf, "", partial=True)
                        if len(batch) < self.LIBRARY_PAGE:
                            break
                    if offset >= self.LIBRARY_MAX:
                        self._library_scan["limit_reached"] = True
                    if count_failed:
                        if offset >= self.LIBRARY_MAX:
                            total_unknown = True
                        else:
                            total += len(shelf) - read_before
                except Exception as err:
                    ok = False
                    failures.append(f"{label}: {err.__class__.__name__}")
                    reasons.setdefault(reason_key, _read_failure(err))
                    log.warning("library refresh failed for %s: %s",
                                label, err.__class__.__name__)

            self._library_reasons = reasons
            self._library_scan.update(running=False, finished=time.monotonic(),
                                      stage="complete" if ok else "error")
            if shelf or ok:
                if total_unknown:
                    total = None
                self._count_cache = (total, time.monotonic())
                self._count_split = {"total": total, "on_disk": on_disk,
                                     "catalogued": catalogued}
                self._publish_if_current(generation, shelf, "; ".join(failures),
                                         partial=not ok or self._library_scan["limit_reached"])
                complete = ok and not self._library_scan["limit_reached"]
                self._library_fingerprint_seen = fingerprint if complete else None
                log.info("library refreshed: %d games across %d librar%s "
                         "(%s on disk, %s catalogued elsewhere)",
                         len(shelf), len(self.game_libraries),
                         "y" if len(self.game_libraries) == 1 else "ies",
                         "?" if on_disk is None else on_disk,
                         "?" if catalogued is None else catalogued)
            else:
                # Keep whatever was last fetched; a transient failure should
                # not empty a shelf that was working a minute ago.
                cached, at, _ = self._library_cache
                self._library_cache = (cached, at, "; ".join(failures))

            delay = self.COUNT_TTL if ok else min(delay * 2, 300)
            self._wait(delay)

    def _library_fingerprint(self):
        """Every library's change signal, or None when any of them cannot say."""
        marks = []
        for cfg, backend in self.game_libraries:
            try:
                mark = library_fingerprint(backend)
            except Exception as err:          # noqa: BLE001 - unknown means read it
                log.info("library change check unavailable for %s: %s",
                         cfg.get("name") or getattr(backend, "name", "library"),
                         err.__class__.__name__)
                return None
            if mark is None:
                return None
            marks.append(mark)
        return (getattr(self, "_library_generation", 0), tuple(marks))

    def _library_unchanged(self, fingerprint) -> bool:
        """Whether the last complete read still describes every library."""
        cached, at, _ = self._library_cache
        return (fingerprint is not None
                and not getattr(self, "_library_force", False)
                and cached is not None
                and not getattr(self, "_library_partial", True)
                and fingerprint == getattr(self, "_library_fingerprint_seen", None)
                and time.monotonic() - at < self.FULL_REFRESH_TTL)

    def request_library_refresh(self) -> None:
        """Read every library in full on the next pass, and start it now."""
        self._library_force = True
        event = getattr(self, "_refresh_now", None)
        if event is not None:
            event.set()

    def _wait(self, seconds: float) -> None:
        """Sleep, but wake early when the libraries change.

        Without this, adding a library on the Libraries page left the shelf
        reading "no library configured" for up to COUNT_TTL -- five minutes of a
        message that was true when it was written and wrong by the time anybody
        read it.
        """
        self._refresh_now.wait(seconds)
        self._refresh_now.clear()

    def _library_scan_status(self) -> tuple[dict, str]:
        """Expose scan progress without paths, credentials, or filesystem reads."""
        state = dict(getattr(self, "_library_scan", {}))
        if not state:
            return {}, ""
        elapsed = max(0, int(state.get("finished", time.monotonic()) - state["started"]))
        status = {k: state[k] for k in ("running", "read", "stage", "library", "limit_reached")
                  if k in state}
        status["elapsed_seconds"] = elapsed
        label = state.get("library") or "the library"
        read = int(state.get("read") or 0)
        if state.get("running"):
            action = "Getting the library count" if state.get("stage") == "counting" else "Reading games"
            message = f"{action} from {label}: {read:,} read, {elapsed}s elapsed."
        elif state.get("stage") == "error":
            message = f"Library read incomplete: {read:,} games read. Check the library connection or mount."
        elif state.get("limit_reached"):
            message = f"Scan limit reached after {read:,} games; more files may remain."
        elif state.get("stage") == "unchanged":
            ago = max(0, int(time.monotonic() - state.get("checked", time.monotonic())))
            status["checked_seconds_ago"] = ago
            message = (f"No changes since the last full read of {read:,} games; "
                       f"checked {ago}s ago.")
        else:
            message = f"Read {read:,} games in {elapsed}s."
        return status, message

    def library_view(self, platform: str = "", q: str = "",
                     offset: int = 0, limit: int = 120, genre: str = "",
                     region: str = "", decade: str = "", origin: str = "",
                     sort: str = "", source: str = "", *, platform_slug: str = "") -> dict:
        """One page of the library, organised the way RomM organises it.

        Platform chips, alphabetical within a platform, server-side search
        and pagination -- because the whole cache is 166k rows and a grid
        that renders all of them is a browser tab that dies.

        Not named `library`: that attribute is the ROM library Path and has
        been since the first commit, so a method of the same name is shadowed
        by it and the route ends up calling a PosixPath.
        """
        names = [cfg.get("name") or getattr(b, "name", "library")
                 for cfg, b in self.game_libraries]
        games, at, err = self._library_cache
        scan, scan_message = self._library_scan_status()
        if games is None:
            where = ", ".join(names) or getattr(self.game_library, "name", "library")
            return {"items": [], "loading": True,
                    "error": err or "",
                    "libraries": names,
                    "scan": scan, "scan_message": scan_message,
                    "message": scan_message or f"Reading the library from {where}…"}

        rows = games
        wanted = str(platform or "").strip().lower()
        if wanted:
            rows = [g for g in rows if str(g.platform).lower() == wanted]
        needle = str(q or "").strip().lower()
        if needle:
            rows = [g for g in rows if needle in str(g.name).lower()]
        if platform_slug:
            rows = [g for g in rows if self._slug_of(g).casefold() == platform_slug]
        if genre:
            low = genre.lower()
            rows = [g for g in rows if any(x.lower() == low for x in g.genres)]
        if region:
            low = region.lower()
            rows = [g for g in rows if any(x.lower() == low for x in g.regions)]
        if decade:
            try:
                start = int(str(decade).rstrip("s"))
                rows = [g for g in rows if g.year and start <= g.year < start + 10]
            except ValueError:
                pass
        if origin:
            low = origin.lower()
            rows = [g for g in rows if (g.origin or "local").lower() == low]
        if source:
            low = source.lower()
            rows = [g for g in rows if (g.provenance or "local").lower() == low]

        # Sorting is over the filtered set, not the page, or "top rated"
        # would mean "the best of the 120 rows you happened to be looking
        # at" -- which is the kind of quiet lie this project exists to avoid.
        if sort == "rating":
            rows = sorted(rows, key=lambda g: (-g.rating, g.name.lower()))
        elif sort == "year":
            rows = sorted(rows, key=lambda g: (-g.year, g.name.lower()))
        elif sort == "name":
            rows = sorted(rows, key=lambda g: g.name.lower())

        offset = max(0, int(offset))
        limit = max(1, min(int(limit or 120), 500))
        page = rows[offset:offset + limit]

        # `grand_total` is how many rows are cached and browsable right now.
        # `totals` is what the library actually holds, straight from the
        # server. They differ while the walk runs and they differ forever on
        # a library past LIBRARY_MAX, and conflating them is how the shelf
        # came to report a different "games" number than the nav badge did on
        # the same screen. Both are published, each labelled for what it is.
        owned_on = self._owned_platforms_by_title()
        items = []
        for g in page:
            row = asdict(g)
            slug = self._slug_of(g).casefold()
            # Only on a row that has one, so a row is still exactly its Game.
            also_on = sorted(owned_on.get(self._title_key(g.name), set()) - {slug})
            if also_on:
                row["also_on"] = also_on
            items.append(row)
        return {"items": items,
                "loading": False,
                "partial": getattr(self, "_library_partial", False),
                "scan": scan, "scan_message": scan_message,
                "total": len(rows),
                "grand_total": len(games),
                "cached_total": len(games),
                "totals": self.library_split(),
                "offset": offset,
                "platforms": getattr(self, "_library_platforms", []),
                "facets": getattr(self, "_library_facets", {}),
                "libraries": names,
                "library": self.game_library.name,
                "age_seconds": int(time.monotonic() - at) if at else None,
                "error": err}

    # -- configuration -----------------------------------------------------

    def _seed_from_env(self, e) -> None:
        """Turn environment variables into stored clients, once.

        Clients were environment-only, so the Settings page could show them and
        not change them. Seeding rather than continuing to read the environment
        means an existing install comes up already configured and is then
        editable like any other -- without the environment silently overriding
        an edit on the next restart.
        """
        if self.store.settings.get("_seeded_clients"):
            return

        def add(kind: str, url: str, **extra):
            if not url:
                return
            from urllib.parse import urlsplit
            parts = urlsplit(url if "//" in url else "http://" + url)
            self.store.put_item("download_clients", {
                "type": kind, "name": CLIENT_TYPES[kind]["label"], "enable": True,
                "host": parts.hostname or "localhost",
                "port": parts.port or CLIENT_TYPES[kind]["default_port"],
                "use_ssl": parts.scheme == "https",
                "url_base": parts.path.strip("/"),
                "category": category_for(e, kind.upper()), **extra,
            })

        add("qbittorrent", e.get("QBITTORRENT_URL", ""),
            username=e.get("QBITTORRENT_USER", ""), password=e.get("QBITTORRENT_PASS", ""),
            api_key=e.get("QBITTORRENT_API_KEY", ""))
        add("sabnzbd", e.get("SABNZBD_URL", ""), api_key=e.get("SABNZBD_API_KEY", ""))
        add("nzbget", e.get("NZBGET_URL", ""),
            username=e.get("NZBGET_USER", ""), password=e.get("NZBGET_PASS", ""))

        if e.get("PROWLARR_URL"):
            self.store.put_item("indexers", {
                "type": "prowlarr", "name": "Prowlarr", "enable": True,
                "url": e.get("PROWLARR_URL", ""), "api_key": e.get("PROWLARR_API_KEY", ""),
            })

        self.store.settings["_seeded_clients"] = True
        self.store.save()

    def _seed_libraries_from_env(self, e) -> None:
        """Turn the single environment library into the first stored entry.

        Gated separately from _seeded_clients, and this matters: an install that
        predates multiple libraries already has _seeded_clients set, so reusing
        that flag would leave it with an empty Libraries page and nothing to
        import into -- an upgrade that silently unconfigures the thing.
        """
        if self.store.settings.get("_seeded_libraries"):
            return
        self.store.settings["_seeded_libraries"] = True

        url = e.get("LIBRARY_URL") or e.get("ROMM_URL", "")
        kind = self.initial_library_kind
        is_lite_folder = self.lite_profile and kind == "folder"
        if is_lite_folder:
            url = ""
        # A folder library has no server, so requiring a URL would silently
        # leave the one kind that needs no configuration with nothing
        # configured. Its path is the whole of it.
        if not url and not (kind == "folder" and str(self.library)):
            # Nothing to seed. Still marked as seeded, so a library added by
            # hand later is not joined by a surprise second entry on the next
            # restart if the environment gains a URL.
            self.store.save()
            return

        self.store.put_item("libraries", {
            "type": kind,
            "name": LIBRARY_TYPES.get(kind, {}).get("label", kind.title()),
            "enable": True,
            "url": url,
            "username": "" if is_lite_folder else e.get("LIBRARY_USERNAME") or e.get("ROMM_USERNAME", ""),
            "password": "" if is_lite_folder else e.get("LIBRARY_PASSWORD") or e.get("ROMM_PASSWORD", ""),
            "api_key": "" if is_lite_folder else e.get("LIBRARY_API_KEY") or e.get("ROMM_API_TOKEN", ""),
            "path": str(self.library),
            "is_default": True,
            "platforms": [],
        })
        self.store.save()

    def reload_libraries(self) -> None:
        """Rebuild every live library from stored configuration.

        Mirrors reload_clients, for the same reason: a library added on the
        Libraries page has to work without a restart.
        """
        # Before anything is built, so a drop-in driver's kind is known by the
        # time stored rows are read. Reloaded on every pass rather than once at
        # import, so dropping in a driver and hitting Reload is enough -- the
        # same expectation the Libraries page already sets for everything else.
        load_backend_plugins()

        self._seed_libraries_from_env(self._env)

        built: list[tuple[dict, object]] = []
        for cfg in self.store.list_items("libraries"):
            if not cfg.get("enable", True):
                continue
            merged_folders = self.platform_folders(cfg)
            build_cfg = dict(cfg, platform_folders=merged_folders) if merged_folders else cfg
            backend = build_library_from_config(build_cfg)
            if backend is not None:
                built.append((cfg, backend))
        self.game_libraries = built

        # Keep the single-library attributes pointed at the default, so the
        # status page, the health check and anything else reading them keep
        # reporting the library most installs have exactly one of.
        # The cached error describes a configuration that no longer exists, so
        # it must not outlive it -- and the refresh is woken rather than left to
        # finish its interval.
        cached = getattr(self, "_library_cache", None)
        # Rows from a server that is no longer configured must not answer for
        # its replacement: RomM game ids are only unique per server.
        identity = tuple((str(cfg.get("romarr_id") or cfg.get("id") or cfg.get("name") or ""),
                          str(cfg.get("type") or ""), str(cfg.get("url") or ""), str(cfg.get("path") or ""),
                          str(cfg.get("name") or ""),
                          tuple(sorted(self.platform_folders(cfg).items())))
                         for cfg, _backend in built)
        if getattr(self, "_library_identity", identity) != identity:
            # Refresh passes already reading the old server check this before publishing.
            self._library_generation = getattr(self, "_library_generation", 0) + 1
        if cached is not None:
            if getattr(self, "_library_identity", identity) != identity:
                self._library_cache = (None, 0.0, "")
            else:
                self._library_cache = (cached[0], cached[1], "")
        self._library_identity = identity
        if getattr(self, "_refresh_now", None) is not None:
            self._refresh_now.set()

        default = self.default_library()
        if default is not None:
            cfg, backend = default
            self.game_library = backend
            self.romm = backend
            if cfg.get("path"):
                self.library = Path(cfg["path"])

    def default_library(self) -> tuple[dict, object] | None:
        """The library a request goes to when no platform rule matches."""
        cfg = route_library([c for c, _ in self.game_libraries], "")
        if cfg is None:
            return None
        for candidate, backend in self.game_libraries:
            if candidate.get("id") == cfg.get("id"):
                return candidate, backend
        return None

    def library_for(self, platform_slug: str) -> tuple[dict, object] | None:
        """Which library a request for this platform is filed into."""
        cfg = route_library([c for c, _ in self.game_libraries], platform_slug)
        if cfg is None:
            return None
        for candidate, backend in self.game_libraries:
            if candidate.get("id") == cfg.get("id"):
                return candidate, backend
        return None

    def game_nfo(self, game_id: str, source: str = "") -> dict:
        """Read an NFO only for a cached game from a configured folder backend."""
        from .libraries import FolderLibrary
        games, _, _ = self._library_cache
        candidates = [g for g in (games or []) if str(g.id) == game_id and g.source == source
                      and (g.origin or "local") == "local"]
        if len(candidates) != 1:
            return {"available": False}
        for cfg, backend in self.game_libraries:
            if isinstance(backend, FolderLibrary):
                # The path must be inside this backend's actual scanned root.
                result = read_nfo(backend._root, str(candidates[0].id))
                if result.get("available") or result.get("reason"):
                    return result
        return {"available": False}

    def _host_roots(self) -> list[str]:
        """Library, download, download-client and data folders the operator configured."""
        roots = [str(self.library_root(cfg)) for cfg in self.store.list_items("libraries")]
        roots += [str(self.library), str(self.store.path.parent)]
        settings = self.store.settings
        roots += [str(settings.get(key) or "") for key in ("download_path", "downloads_path", "complete_path")]
        from .path_guard import mapped, usable_root
        mappings = settings.get("remote_path_mappings") or []
        for client in self.store.list_items("download_clients"):
            for key in ("save_path", "savepath", "download_dir", "directory"):
                reported = str(client.get(key) or "")
                if reported:
                    # The client's own spelling and where that folder is here.
                    roots += [reported, mapped(reported, mappings)]
        # These come from API-writable settings: never the whole disk or a
        # system folder, so a client cannot widen confinement that way.
        return [root for root in dict.fromkeys(roots) if usable_root(root)]

    def exo2romm_roots(self) -> list[str]:
        """Folders eXo2romm may read and write: libraries, downloads, data and eXoDOS.

        Extra folders come from the operator's environment only: an API client
        must not be able to widen its own confinement.
        """
        from .path_guard import env_roots
        roots = self._host_roots() + env_roots(self._env, "EXO2ROMM_ROOTS")
        roots += ["/data/eXoDOS", "/var/lib/romm/library"]   # the shipped default profile
        return list(dict.fromkeys(roots))

    def extension_import_roots(self) -> list[str]:
        """Folders the browser extension may ask ROMarr to import from."""
        from .path_guard import env_roots
        roots = self._host_roots() + [str(Path.home() / "Downloads")]
        roots += env_roots(self._env, "ROMARR_IMPORT_ROOTS")
        return list(dict.fromkeys(roots))

    def library_root(self, cfg: dict) -> Path:
        """Where ROMs are filed for one library, falling back to the default."""
        return Path(cfg.get("path") or self.library)

    def library_layout(self, cfg: dict) -> str:
        """The directory shape for one library: its own setting, or the global
        default. `flat` = <root>/<platform>/<rom>, `nested` = the same with a
        `roms/` level, matching RomM's Structure A and B."""
        if (cfg or {}).get("type") == "retrobat":
            return "flat"
        store = getattr(self, "store", None)
        fallback = store.settings.get("library_layout") if store is not None else "flat"
        return str((cfg or {}).get("layout") or fallback or "flat")

    def platform_folders(self, cfg: dict | None = None) -> dict[str, str]:
        """Per-platform folder name overrides, merging global and library settings."""
        merged: dict[str, str] = {}
        store = getattr(self, "store", None)
        global_folders = store.settings.get("platform_folders") if store is not None else {}
        for source in (global_folders,
                       RETROBAT_FOLDERS if (cfg or {}).get("type") == "retrobat" else {},
                       (cfg or {}).get("platform_folders")):
            if isinstance(source, dict):
                for k, v in source.items():
                    if k and v:
                        merged[str(k)] = str(v)
            elif isinstance(source, list):
                for row in source:
                    if isinstance(row, dict):
                        k = row.get("platform") or row.get("slug")
                        v = row.get("folder") or row.get("name")
                        if k and v:
                            merged[str(k)] = str(v)
        return merged

    def _rescan_library(self, target_lib, target_cfg: dict | None,
                        platform_slug: str, *,
                        platform_folders: dict[str, str] | None = None) -> None:
        """Trigger a library rescan, forwarding custom `platform_folders` when supported."""
        rescan = getattr(target_lib, "rescan", None)
        if not callable(rescan):
            return
        folders = (platform_folders if platform_folders is not None
                   else self.platform_folders(target_cfg))
        custom = _custom_platform_folder(platform_slug, folders)
        if custom:
            try:
                params = inspect.signature(rescan).parameters
                accepts_fs_slug = ("fs_slug" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in params.values()))
            except (TypeError, ValueError):
                accepts_fs_slug = False
            if accepts_fs_slug:
                rescan(platform_slug, fs_slug=custom)
                return
        rescan(platform_slug)

    def path_hint(self, root: Path) -> str:
        """Why a library path is missing, and which fix applies.

        "ROM library: Not available /mnt/roms" is a true statement that helps
        nobody -- it was the first thing a new user reported, having mounted the
        volume somewhere else entirely. Two different mistakes produce it and
        they need opposite fixes, so this distinguishes them.

        The nastier one is second: a path stored on first run outranks the
        environment forever after, deliberately, so that a saved decision is not
        undone by a restart. The cost is that correcting LIBRARY_PATH in compose
        appears to do nothing at all. If the environment names a path that does
        exist while the stored one does not, that is almost certainly what has
        happened, and the fix is the Settings page rather than the compose file.
        """
        if root.exists():
            return ""
        env_path = self._env.get("LIBRARY_PATH") or self._env.get("ROMM_LIBRARY", "")
        if env_path and str(root) != env_path and Path(env_path).exists():
            return (f"{root} does not exist in this container, but {env_path} "
                    f"does. {root} was stored on first run, and a stored path "
                    "outranks the environment -- change it on the Settings page, "
                    "because editing the environment will not move it.")
        return (f"{root} does not exist in this container. Mount your library "
                "volume there, or change the path on the Settings page.")

    def libraries_status(self) -> list[dict]:
        """Every library, whether it answers, and where it files ROMs.

        Reported for all of them rather than only the reachable ones: "Retrom:
        not answering" is the answer to "why did my PSX request go to RomM", and
        hiding the row hides the answer.
        """
        out = []
        # The library that takes every platform no rule names: the one marked
        # default, else the first enabled one (`route_library`). Reported so
        # the page can say where unmatched platforms really go, instead of
        # reading "is_default" alone and calling the fallback library unused.
        # One snapshot for both, so a reload between them cannot leave the
        # page with rows whose fallback library is no longer among them.
        libraries = list(self.game_libraries)
        fallback = route_library([c for c, _ in libraries], "")
        fallback_id = fallback.get("id") if fallback else None
        for cfg, backend in libraries:
            root = self.library_root(cfg)
            name = cfg.get("name") or getattr(backend, "name", "")
            detail = self._library_reasons.get(str(cfg.get("id") or name), "")
            out.append({
                "id": cfg.get("id"),
                "name": name,
                "type": cfg.get("type", ""),
                "url": cfg.get("url", ""),
                "path": str(root),
                "path_exists": root.exists(),
                "path_hint": self.path_hint(root),
                "is_default": bool(cfg.get("is_default")),
                "catches_rest": fallback is not None and cfg.get("id") == fallback_id,
                "platforms": cfg.get("platforms") or [],
                # Answering and usable are different questions, and conflating
                # them is how a library with rejected credentials showed as OK
                # while ROMarr could not read a single game out of it. The
                # heartbeat is deliberately unauthenticated so a slow server
                # does not stall the page; that makes it a liveness check, not
                # a verdict on whether the library works.
                "ok": bool(backend.reachable()),
                "readable": not detail,
                "detail": detail,
            })
        return out

    def _nzb_allowed_origins(self) -> tuple[str, ...]:
        """Return configured Prowlarr and direct indexer origins allowed for NZB fetches."""
        urls: list[str] = []
        prowlarr_cfg = getattr(self.prowlarr, "_config", None)
        if prowlarr_cfg is not None:
            url = str(getattr(prowlarr_cfg, "base_url", "") or "").strip()
            if url:
                urls.append(url)
        stored_prowlarr = str(self.store.settings.get("_prowlarr_url") or "").strip()
        if stored_prowlarr:
            urls.append(stored_prowlarr)
        for cfg in self.store.list_items("indexers"):
            if not cfg.get("enable", True):
                continue
            url = str(cfg.get("url") or "").strip()
            if url:
                urls.append(url)
        return tuple(dict.fromkeys(urls))

    def _build_client(self, cfg: dict, *, use_plugin: bool = True):
        """Instantiate a configured client, preserving legacy 1-arg build_client mocks.

        An MDM client takes its connection from the Mister Download Manager
        plugin once that plugin's mode is set (`mdm_plugin.apply`), unless
        `use_plugin` is off -- the form's Test button tries what the form shows.
        """
        if use_plugin:
            from . import mdm_plugin
            cfg = mdm_plugin.apply(cfg)
        params = inspect.signature(build_client).parameters.values()
        if any(p.name == "data_dir" or p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
            client = build_client(cfg, data_dir=str(self.store.path.parent))
        else:
            client = build_client(cfg)
        if client is not None and hasattr(client, "allowed_origins_provider"):
            client.allowed_origins_provider = self._nzb_allowed_origins
        if isinstance(client, (QBittorrent, Transmission)):
            client._selection_lock = self._collection_source_lock
            client.owned_torrents_provider = lambda: {
                str(job.get("torrent_hash") or "").lower()
                for job in self.store.list_items("collection_sources")
                if job.get("torrent_hash") and job.get("client_id") == getattr(client, "romarr_id", "")
                and job.get("status") in ("running", "restore-needed")}
        if isinstance(client, Transmission):
            from collections import Counter

            client.queued_torrents_provider = lambda: Counter(
                identity for item in list(self.queue)
                if (identity := active_torrent_queue_hash(item, getattr(client, "romarr_id", ""))))
        return client

    def _path_mappings_for(self, client=None, path: str = "") -> list[dict]:
        """Return remote->local path mappings for `client`, client override first.

        When multiple clients (e.g. qBittorrent and SABnzbd in separate
        containers) both report `/downloads`, per-client Remote Path / Local Path
        overrides let each client map to its own mount point inside ROMarr.
        When `path` matches the client's own mapping, only that mapping is
        returned so a longer global prefix cannot hijack another client's files.
        """
        mappings: list[dict] = []
        if client is not None:
            per_client = getattr(client, "romarr_path_mapping", None)
            if isinstance(per_client, dict):
                remote = str(per_client.get("remote") or "").strip().rstrip("/\\")
                local = str(per_client.get("local") or "").strip().rstrip("/\\")
                if remote and local:
                    entry = {"remote": remote, "local": local}
                    if path:
                        text = str(path)
                        if text == remote or text.startswith(remote + "/") or text.startswith(remote + "\\"):
                            return [entry]
                    mappings.append(entry)
        global_maps = self.store.settings.get("remote_path_mappings") or []
        if isinstance(global_maps, list):
            mappings.extend(global_maps)
        return mappings

    def reload_clients(self) -> None:
        """Rebuild the live clients from stored configuration.

        Called after any edit so a saved change takes effect immediately --
        an *arr that needs restarting to use a client you just added is not
        one anybody would call configured.
        """
        with self._metadata_lock:
            try:
                self.store.coalesce_hub_clients()
            except OSError as exc:
                log.warning("could not save ROM Hub client cleanup: %s", exc)
            previous_transmission = {
                (type(client), getattr(client, "romarr_id", "")): client
                for client in self.clients if isinstance(client, Transmission)
            }
            clients = []
            for cfg in self.store.list_items("download_clients"):
                if not cfg.get("enable", True):
                    continue
                client = self._build_client(cfg)
                if client is not None:
                    client.romarr_id = str(cfg.get("id") or "")
                    client.romarr_name = str(cfg.get("name") or "")
                    remote_path = str(cfg.get("remote_path") or "").strip()
                    local_path = str(cfg.get("local_path") or "").strip()
                    if remote_path and local_path:
                        client.romarr_path_mapping = {"remote": remote_path, "local": local_path}
                    previous = previous_transmission.get((type(client), client.romarr_id))
                    if previous is not None and client.romarr_id:
                        try:
                            if previous.endpoint_id() == client.endpoint_id():
                                client._pending_labels = previous._pending_labels
                        except ValueError:
                            pass
                    # A client that has to READ a file another host wrote needs
                    # the translation table, and the table belongs to the install
                    # rather than to any one client row -- so it is handed over
                    # here, where both are in scope, instead of being duplicated
                    # into every configuration that might need it.
                    if hasattr(client, "path_mappings"):
                        client.path_mappings = self._path_mappings_for(client)
                    clients.append(client)
            self.clients = clients

            # The first enabled Prowlarr entry drives search. Deleting or
            # disabling it clears the active Prowlarr client so its proxied
            # indexers are no longer returned (#378).
            active_prowlarr = None
            active_prowlarr_url = ""
            for cfg in self.store.list_items("indexers"):
                if cfg.get("type") == "prowlarr" and cfg.get("enable", True):
                    try:
                        timeout = indexer_timeout(cfg)
                    except ValueError:
                        log.warning("Skipping stored Prowlarr entry with invalid timeout")
                        continue
                    try:
                        indexer_ids = parse_prowlarr_indexer_ids(cfg.get("indexer_ids"))
                    except ValueError:
                        log.warning("Ignoring invalid stored Prowlarr indexer_ids; searching all indexers")
                        indexer_ids = ()
                    active_prowlarr = Prowlarr(ProwlarrConfig(
                        base_url=cfg.get("url", ""), api_key=cfg.get("api_key", ""),
                        timeout=timeout, indexer_ids=indexer_ids))
                    active_prowlarr_url = cfg.get("url", "")
                    break
            if active_prowlarr is not None:
                self.prowlarr = active_prowlarr
                self.store.settings["_prowlarr_url"] = active_prowlarr_url
            else:
                self.prowlarr = Prowlarr(ProwlarrConfig(base_url="", api_key=""))
                self.store.settings["_prowlarr_url"] = ""

            # Directly-configured Torznab and Newznab indexers. These were
            # storable, editable and testable but never searched, so an operator
            # could add one, watch Test pass, and never see a result from it.
            direct = []
            for cfg in self.store.list_items("indexers"):
                if not cfg.get("enable", True):
                    continue
                try:
                    indexer = build_indexer(cfg)
                except ValueError:
                    log.warning("Skipping stored indexer with invalid configuration")
                    continue
                if indexer is not None:
                    direct.append(indexer)
            self.indexers = direct

    def safe_settings(self) -> dict:
        """Settings with every stored credential masked.

        The raw settings hold download client passwords and indexer API keys in
        plaintext, and this endpoint feeds a browser. Returning them verbatim
        put real credentials in a page anyone who reached the UI could read --
        including the qBittorrent password. Masking here rather than at each
        call site means a new secret field is covered the moment it is declared.
        """
        out = dict(self.store.settings)
        installed_channel = self._installed_update_channel()
        if installed_channel:
            out["update_channel"] = installed_channel
        out["update_channel_managed"] = bool(installed_channel)
        # An MDM client's form shows the plugin's settings once they are the
        # ones in force, so what is edited is what runs.
        from . import mdm_plugin
        mdm_now = mdm_plugin.settings()
        out["download_clients"] = [redact(mdm_plugin.apply(c, mdm_now))
                                   for c in out.get("download_clients", [])]
        out["indexers"] = [redact_indexer(i) for i in out.get("indexers", [])]
        out["libraries"] = [redact_library(lib) for lib in out.get("libraries", [])]
        # General Settings shows the configured, enabled qBittorrent clients.
        # The legacy _qbit_url is only the startup environment value.
        qbit_urls = []
        for client in self.clients:
            if not isinstance(client, QBittorrent):
                continue
            url = str(client._config.base_url or "")
            if not url:
                continue
            try:
                parts = urlsplit(url)
            except ValueError:
                continue
            # A pasted URL can contain embedded credentials; never expose them.
            netloc = parts.netloc.rsplit("@", 1)[-1]
            qbit_urls.append(urlunsplit((parts.scheme, netloc, parts.path, "", "")))
        out["_qbit_urls"] = qbit_urls
        # The two settings that ARE the credential. Removed by name rather
        # than by a leading-underscore rule, because the other underscore keys
        # (`_prowlarr_url`, `_romm_url`, `_stream_url`) are deliberately shown
        # -- a rule would have hidden the wrong half of them.
        # `_peers` carries one bearer token per relationship. It is removed
        # here by name for the same reason as the two above: the underscore
        # is a naming convention, not a boundary, and `_romm_url` proves the
        # convention is not a reliable one to filter on.
        out["github_token_set"] = bool(str(out.get("_github_token") or "").strip())
        out["nexus_mods_api_key_set"] = bool(str(out.get(nexus_mods.SETTING_KEY) or "").strip())
        for secret in ("_api_key", "_password_hash", "_peers",
                       "_oidc_client_secret", "_github_token", nexus_mods.SETTING_KEY):
            out.pop(secret, None)
        # Everything else that carries a credential, by the same masking the
        # dedicated endpoints already use. The dedicated endpoints masked these;
        # this one did not, so GET/PUT /api/v1/config returned the IGDB token,
        # notification webhook URLs and import-list keys in the clear.
        for key, fields in MASKED_ITEM_FIELDS.items():
            if isinstance(out.get(key), list):
                out[key] = [mask_item(item, fields) for item in out[key]]
        out.pop("owned_devices", None)
        # Handheld Sync keeps its RomM token in its own secret store; only its
        # two plain settings are ever shown here, whatever an old file holds.
        handheld = out.get("handheld_sync")
        if isinstance(handheld, dict):
            out["handheld_sync"] = {k: handheld[k] for k in ("projections_root", "romm_url")
                                    if k in handheld}
        out.pop("giveaway_history", None)
        for item in out.get("import_lists", []):
            if isinstance(item, dict):
                item.pop("owned_snapshot", None)
        for key, value in list(out.items()):
            if (isinstance(value, str) and value
                    and any(t in key.lower() for t in _SECRET_KEY_WORDS)):
                out[key] = SECRET_MASK
        if "@" in str(out.get("redis_url") or ""):
            # A Redis address can carry its password (redis://:pw@host).
            out["redis_url"] = SECRET_MASK
        if isinstance(out.get("chat_agent"), dict):
            # The chat agent's provider key is nested, so the rule above misses it.
            chat = dict(out["chat_agent"])
            chat["api_key"] = SECRET_MASK if chat.get("api_key") else ""
            out["chat_agent"] = chat
        return out

    @staticmethod
    def _restore_list_sync_fields(item: dict, stored: dict) -> None:
        """Carry sync data across edits to the same storefront account."""
        if (item.get("type") == "epic" and item.get("epic_code")
                and item["epic_code"] != stored.get("epic_code")
                and item.get("epic_refresh") == stored.get("epic_refresh")):
            item.pop("epic_refresh", None)
        same_account = all((item.get(key) or "") == (stored.get(key) or "")
                           for key in LIST_ACCOUNT_FIELDS)
        for key in LIST_SYNC_FIELDS:
            item.pop(key, None)
            if same_account and key in stored:
                item[key] = stored[key]

    def restore_masked_items(self, patch: dict) -> dict:
        """Undo masking in a settings patch so a masked echo never overwrites a secret."""
        for key, fields in MASKED_ITEM_FIELDS.items():
            items = patch.get(key)
            if not isinstance(items, list):
                continue
            stored = {str(i.get("id")): i for i in self.store.settings.get(key, [])
                      if isinstance(i, dict) and i.get("id")}
            fixed = []
            for item in items:
                if isinstance(item, dict):
                    old = stored.get(str(item.get("id")), {})
                    item = dict(item)
                    for f in fields:
                        if item.get(f) in (SECRET_MASK, None) or (f in item and item[f] == ""
                                                                  and old.get(f)):
                            item[f] = old.get(f, "")
                    if key == "import_lists":
                        self._restore_list_sync_fields(item, old)
                fixed.append(item)
            patch[key] = fixed
        for key in list(patch):
            if (isinstance(patch[key], str) and patch[key] == SECRET_MASK
                    and (key == "redis_url" or any(t in key.lower() for t in _SECRET_KEY_WORDS))):
                patch[key] = self.store.settings.get(key, "")
        # Settings owned by their own endpoints (/api/v1/chat/config,
        # /api/v1/cloud/*, /api/v1/handheld/settings): a settings save echoes
        # them, and must not rewrite them.
        for key in SERVER_OWNED_SETTINGS:
            # Dropped rather than echoed back: writing a snapshot taken here
            # could undo a change a dedicated endpoint saved a moment ago.
            patch.pop(key, None)
        return patch



    def backlog_store(self) -> BacklogStore:
        with self._lock:
            store = getattr(self, "_backlog_store", None)
            if store is None:
                store = BacklogStore(Path(self.store.path).parent / "backlog.db")
                self._backlog_store = store
            return store

    def play_journal(self):
        """The per-game play journal and screenshot gallery, opened lazily."""
        from .play_journal import PlayJournal
        with self._lock:
            journal = getattr(self, "_play_journal", None)
            if journal is None:
                state = Path(self.store.path).parent
                journal = PlayJournal(state / "backlog.db", state / "screenshots")
                self._play_journal = journal
            return journal

    def report_manager(self):
        """Create the bounded local report service lazily for authenticated requests."""
        from .file_reports import FileReports
        with self._lock:
            if not hasattr(self, "_reports_manager"):
                self._reports_manager = FileReports(lambda: self.library, self.store.path.parent,
                    lambda: dict(self.store.settings), self._env, version=VERSION)
            return self._reports_manager

    def _cloud_close(self) -> None:
        """Unmount cloud mounts and stop rclone when ROMarr exits."""
        try:
            self.cloud_jobs.unmount_all()
        except Exception:                          # noqa: BLE001 - exiting anyway
            pass
        try:
            self.cloud.close()
        except Exception:                          # noqa: BLE001 - exiting anyway
            pass

    def setup_status(self) -> dict:
        """A quick setup checklist, without probing services or returning secrets."""
        def rows(key):
            return [{"id": str(row.get("id") or ""),
                     "name": str(row.get("name") or row.get("type") or "Unnamed"),
                     "type": str(row.get("type") or ""),
                     "enabled": bool(row.get("enable", True))}
                    for row in self.store.list_items(key)]

        libraries = rows("libraries")
        clients = rows("download_clients")
        indexers = rows("indexers")
        guide = self.store.settings.get("_setup_guide") or {}
        established = bool(libraries or clients or indexers
                           or self.store.events or self.store.wanted)
        return {
            "suggested": (not established or self.lite_profile)
                         and not bool(guide.get("dismissed")),
            "dismissed": bool(guide.get("dismissed")),
            "mode": guide.get("mode", "organize"),
            "library_path": str(self.library),
            "libraries": libraries,
            "download_clients": clients,
            "indexers": indexers,
            "dat_path": str(self.store.settings.get("dat_path") or ""),
            # Status pages never wait for a DAT load still in progress.
            "dat_loaded": len(self._dats_now().dats),
            "dat_games": sum(len(dat.games) for dat in self._dats_now().dats),
            "dat_loading": self.dats_status()["loading"],
            "hub_available": hub.available(),
        }

    def finish_setup_guide(self, mode: str = "organize") -> dict:
        """Remember Skip or Finish; the guide remains available in Settings."""
        self.store.settings["_setup_guide"] = {
            "dismissed": True,
            "mode": mode if mode in {"organize", "download"} else "organize",
        }
        self.store.save()
        return {"ok": True}

    def claim_setup(self, password: str) -> str | None:
        """Hash outside the claim lock, then atomically persist and claim ownership."""
        candidate_hash = self.auth.hash_password(password)
        with self._setup_lock:
            if self.claimed:
                return None
            with self.store._lock:
                had_previous = "_password_hash" in self.store.settings
                previous_hash = self.store.settings.get("_password_hash")
                self.store.settings["_password_hash"] = candidate_hash
                try:
                    self.store.save(raise_on_error=True)
                except Exception:
                    if had_previous:
                        self.store.settings["_password_hash"] = previous_hash
                    else:
                        self.store.settings.pop("_password_hash", None)
                    raise
            self.auth.password_hash = candidate_hash
            self.claimed = True
            log.info("this install has been claimed; setup is now closed")
            return self.auth.issue_session()

    def setup_dats(self, directory: str) -> dict:
        """Validate the optional DAT folder and explain an empty result."""
        directory = str(directory or "").strip()
        if not directory:
            return {"ok": False, "error": "Choose the folder containing your DAT files."}
        if not Path(directory).is_dir():
            return {"ok": False,
                    "error": "That folder is not available to ROMarr. Check the path and, "
                             "if you use Docker, its folder mount."}
        with self._dat_reload_lock:
            result = self._reload_dats(directory, preserve_on_empty=True)
            if result.get("error") or not result.get("loaded"):
                # A rejected candidate was never published to active readers.
                if result.get("error"):
                    return {"ok": False, **result}
                return {"ok": False, **result,
                        "error": "No readable DATs were found. Choose a folder containing "
                                 "No-Intro or Redump .dat, .xml, or .zip files."}
            self.store.save()
            return {"ok": True, **result,
                    "message": f"Loaded {result['loaded']} DAT(s). You can now verify files "
                               "and compare your collection."}

    # --- inbound webhooks -------------------------------------------------

    @staticmethod
    def parse_request_webhook(body: dict) -> tuple[str, str] | None:
        """Read a game and a platform out of a request front-end's webhook.

        GG Requestz posts a notification-shaped event: a human title and
        message, with the useful parts nested under `data`. Everything needed
        is in data.game_title and data.platforms; the rest is for a human to
        read in a chat client.

        Returns None rather than guessing when the payload is not a game
        request -- a webhook endpoint receives whatever anybody points at it.
        """
        if not isinstance(body, dict):
            return None
        data = body.get("data")
        if not isinstance(data, dict):
            data = {}

        kind = str(body.get("type") or data.get("request_type") or "").lower()
        if kind and "game" not in kind:
            return None

        game = str(data.get("game_title") or body.get("game") or "").strip()
        if not game:
            # Fall back to the human title, which reads
            # "New Game Request: <title>".
            title = str(body.get("title") or "")
            if ":" in title:
                game = title.split(":", 1)[1].strip()
        if not game:
            return None

        platforms = data.get("platforms") or data.get("platform") or body.get("platform")
        if isinstance(platforms, str):
            platforms = [platforms]
        platform = str((platforms or [""])[0]).strip()
        return (game, platform)

    def handle_request_webhook(self, body: dict) -> dict:
        """Accept a request event and grab it, without making the caller wait.

        A search fans out across every indexer and can take most of a minute.
        A webhook sender is entitled to a prompt answer and will retry or log a
        failure if it does not get one -- so this acknowledges immediately and
        does the work on a thread. What actually happened lands in History,
        which is where somebody would look for it anyway.
        """
        parsed = self.parse_request_webhook(body)
        if parsed is None:
            log.warning("GG Requestz webhook rejected: not a game request")
            return {"ok": False, "error": "not a game request"}
        game, platform_name = parsed

        platform = resolve(platform_name) if platform_name else None
        if platform is None:
            # Recorded rather than dropped: an unknown platform is a mapping
            # problem somebody can fix, and silence would hide it.
            self.store.record(Event(kind="failed", game=game,
                                    platform=platform_name or "unknown",
                                    detail=f"unknown platform: {platform_name!r}"))
            log.warning("GG Requestz webhook rejected: unknown platform %r "
                        "for %r", platform_name, game)
            return {"ok": False, "error": f"unknown platform: {platform_name!r}",
                    "game": game}

        log.info("GG Requestz webhook accepted: %r for %s", game, platform.slug)
        self.discord_bot.publish("request", game, platform.slug)
        threading.Thread(target=self._dispatch_gg_request, args=(game, platform.slug),
                         daemon=True).start()
        return {"ok": True, "accepted": True, "game": game, "platform": platform.slug}

    def _dispatch_gg_request(self, game, platform_slug):
        """Run the usual GG Requestz workflow and report a failed handoff."""
        try:
            result = self.request(game, platform_slug)
        except Exception:
            self.discord_bot.publish("request_failed", game, platform_slug)
            raise
        if result and not result.get("ok"):
            self.discord_bot.publish("request_failed", game, platform_slug)

    def test_indexer(self, cfg: dict) -> dict:
        """Try an indexer configuration without saving it.

        Tested through the same client the search path uses, so a green Test
        means the search will work. The previous version issued its own ad-hoc
        caps request, which could pass against a URL the searcher would then
        have handled differently.
        """
        kind = str(cfg.get("type") or "").lower()
        if kind == "hydra":
            # A source has no key to reject. What matters is whether it reads,
            # and whether each kind of link in it has a client to go to.
            from .hydra import check_config
            return check_config(cfg, self.clients)
        url, key = cfg.get("url", ""), cfg.get("api_key", "")
        if not url:
            return {"ok": False, "message": "a URL is required"}
        if key == "********":
            # The placeholder reached here with nothing stored to merge it
            # against -- testing eight asterisks would produce a 401 and a
            # misleading "Rejected the API key".
            return {"ok": False,
                    "message": "the API key field still holds the masked "
                               "placeholder -- type the real key"}
        try:
            if kind == "prowlarr":
                selected_ids = parse_prowlarr_indexer_ids(cfg.get("indexer_ids"))
                probe = Prowlarr(ProwlarrConfig(
                    base_url=url, api_key=key, timeout=indexer_timeout(cfg),
                    indexer_ids=selected_ids))
                indexers = probe.indexers()
                private = sum(1 for i in indexers if i.get("privacy") == "private")
                msg = f"Connected, {len(indexers)} indexer(s), {private} private"
                by_id = {
                    int(i["id"]): str(i.get("name") or i["id"])
                    for i in indexers
                    if isinstance(i, dict) and i.get("id") is not None
                }
                if selected_ids:
                    missing_ids = [i for i in selected_ids if i not in by_id]
                    matched_count = len(selected_ids) - len(missing_ids)
                    msg += f" — searching {matched_count} selected ({', '.join(str(i) for i in selected_ids)})"
                    if missing_ids:
                        msg += f"; unknown ID(s): {', '.join(str(i) for i in missing_ids)}"
                if by_id:
                    preview = ", ".join(f"{iid}:{name}" for iid, name in list(by_id.items())[:12])
                    if len(by_id) > 12:
                        preview += f", +{len(by_id) - 12} more"
                    msg += f" | IDs: {preview}"
                return {"ok": True, "message": msg}
            probe = build_indexer(cfg)
            if probe is None:
                return {"ok": False, "message": f"unknown indexer type: {kind!r}"}
            # Both protocols answer a caps query, which needs no search term and
            # so tests the credential without asking the site to run a query.
            probe.caps()
            return {"ok": True, "message": "Connected"}
        except Exception as err:
            import requests as _rq
            if isinstance(err, _rq.HTTPError) and err.response is not None \
                    and err.response.status_code in (401, 403):
                return {"ok": False, "message": "Rejected the API key"}
            return {"ok": False, "message": f"{type(err).__name__}: {err}"}

    def test_client(self, cfg: dict, *, use_plugin: bool = True) -> dict:
        """Try a configuration without saving it, the way *arr's Test does."""
        client = self._build_client(cfg, use_plugin=use_plugin)
        if client is None:
            return {"ok": False, "message": f"unknown client type: {cfg.get('type')!r}"}
        try:
            ok = client.reachable()
        except Exception as err:
            return {"ok": False, "message": f"{type(err).__name__}: {err}"}
        detail = str(getattr(client, "detail", "") or "").strip()
        if ok:
            msg = f"Connected ({detail})" if detail else "Connected"
        else:
            msg = detail or "Could not connect or authenticate"
        return {"ok": bool(ok), "message": msg}

    def _library_folder_warnings(self, backend, cfg: dict,
                                 root: Path) -> list[str]:
        """Warn when RomM folder bindings or disk folders diverge from `platform_folders`."""
        warnings: list[str] = []
        seen: set[str] = set()

        def _add(msg: str) -> None:
            if msg not in seen:
                seen.add(msg)
                warnings.append(msg)

        folders = self.platform_folders(cfg)
        known_romm = {p.slug: p for p in PLATFORMS}
        known_romm.update({romm_fs_slug(p.slug): p for p in PLATFORMS})
        lister = (getattr(backend, "platform_bindings", None)
                  or getattr(backend, "platforms", None))
        if callable(lister):
            try:
                rows = lister() or []
            except Exception as err:
                log.debug("romm binding check skipped: %s", err)
                rows = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                raw_slug = str(row.get("slug") or "").strip()
                fs_slug = str(row.get("fs_slug") or "").strip()
                if not raw_slug or not fs_slug:
                    continue
                label = str(row.get("platform") or raw_slug)
                plat = known_romm.get(raw_slug.lower())
                if plat is None and int(row.get("count") or 0) <= 0:
                    continue
                if plat is None:
                    plat = resolve(raw_slug)
                canon = plat.slug if plat is not None else raw_slug.lower()
                custom = _custom_platform_folder(canon, folders)
                default_slug = romm_fs_slug(canon)
                if custom:
                    # Only compare populated rows or canonical slug entries so an empty
                    # sibling platform in RomM (e.g. `nintendo-dsi`) does not falsely
                    # flag an `nds` custom folder override.
                    if fs_slug != custom and (raw_slug.lower() in {canon, default_slug}
                                              or int(row.get("count") or 0) > 0):
                        _add(f"RomM binds '{label}' ({raw_slug}) to '{fs_slug}', "
                             f"while ROMarr's platform_folders uses '{custom}'")
                elif plat is not None and fs_slug not in {default_slug, canon, raw_slug.lower()}:
                    _add(f"RomM binds '{label}' ({raw_slug}) to '{fs_slug}', "
                         f"while ROMarr will write to '{default_slug}' without a "
                         "platform_folders override")

        checked_canon: set[str] = set()
        for raw_key in folders:
            plat = resolve(raw_key) or by_slug(str(raw_key).strip().lower())
            if plat is None or plat.slug in checked_canon:
                continue
            checked_canon.add(plat.slug)
            custom = _custom_platform_folder(plat.slug, folders)
            default_slug = romm_fs_slug(plat.slug)
            if custom and custom != default_slug and (root / default_slug).is_dir():
                _add(f"Default folder '{default_slug}' exists alongside "
                     f"platform_folders '{custom}' and may cause duplicate "
                     "platforms in RomM")
        return warnings

    def test_library(self, cfg: dict) -> dict:
        """Try a library configuration without saving it.

        Reports the path separately from the connection, because they fail for
        unrelated reasons and the fix differs: an unreachable URL is a wrong
        address or a stopped server, while a missing path on a reachable library
        is almost always a volume that was never mounted into this container.
        """
        backend = build_library_from_config(cfg)
        if backend is None:
            return {"ok": False, "message": f"unknown library type: {cfg.get('type')!r}"}

        root = Path(cfg.get("path") or "")
        path_ok = bool(cfg.get("path")) and root.exists()
        try:
            ok = backend.reachable()
        except Exception as err:
            return {"ok": False, "path_ok": path_ok,
                    "message": f"{type(err).__name__}: {err}"}

        if not ok:
            return {"ok": False, "path_ok": path_ok,
                    "message": "Could not connect or authenticate"}
        if not cfg.get("path"):
            return {"ok": False, "path_ok": False,
                    "message": "Connected, but no library path is set -- "
                               "nothing can be imported"}
        if not path_ok:
            return {"ok": False, "path_ok": False,
                    "message": f"Connected, but {root} does not exist here. "
                               "Mount it into ROMarr, or correct the path."}
        if str(cfg.get("type") or "romm").lower() == "romm":
            try:
                warnings = self._library_folder_warnings(backend, cfg, root)
            except Exception as err:
                log.debug("library folder warning check failed: %s", err)
                warnings = []
            if warnings:
                summary = "; ".join(warnings[:3])
                if len(warnings) > 3:
                    summary += f" (+{len(warnings) - 3} more)"
                return {"ok": True, "path_ok": True,
                        "message": f"Connected -- Warning: {summary}",
                        "warnings": warnings}
        return {"ok": True, "path_ok": True, "message": "Connected"}

    # -- operations --------------------------------------------------------

    def health(self) -> dict:
        libraries = self.libraries_status()
        return {
            "ok": True,
            "prowlarr": bool(self.prowlarr._config.api_key),
            # The default library, kept under the old key so anything already
            # watching /api/health -- a monitor, a healthcheck -- keeps working.
            "romm": self.romm.reachable(),
            "library": self.library.exists(),
            "library_path": str(self.library),
            "library_path_hint": self.path_hint(self.library),
            "libraries": libraries,
            "libraries_ok": sum(1 for lib in libraries if lib["ok"]),
            "libraries_total": len(libraries),
            "platforms": len(PLATFORMS),
            "queued": len(self.queue),
            "dats": self.dats_status(),
        }

    def search(self, game: str, platform_name: str = "") -> dict:
        """What a request for this game would find, without grabbing it.

        Runs the same search the request path runs. It previously issued only
        the narrow `"<game> <platform>"` query against Prowlarr, so the one
        endpoint an operator would reach for to ask "why did this fail" gave a
        different -- and much worse -- answer than the real request: four
        results and no pick, where the merged search finds twenty.

        `rejected` is reported because "found 21, best null" is otherwise
        unanswerable without reading the source. The top few scores say whether
        nothing matched the title, everything was the wrong platform, or a
        release was simply just below the bar.
        """
        platform = resolve(platform_name) if platform_name else None
        # Both branches have to survive an indexer failing. _search_releases
        # already isolates each source, but the no-platform branch queried
        # Prowlarr unprotected, so one aggregate search exceeding its 60s
        # timeout took the whole request down -- and an unrecognised platform
        # name silently routes here, which is how `?platform=psx` returned no
        # status code at all rather than a result or an error.
        # Without a platform the same merged search runs with the bare title
        # only, so every directly added indexer (a Hydra source, a Torznab
        # feed) is asked too -- not Prowlarr and the Hub alone.
        releases = self._search_releases(game, platform)
        asked = self._request_parts(game, platform)
        favoured = self._preferred_group(game, platform)
        profile = self.profile_for(platform)
        dat_entry = self._dat_entry_for(platform)
        pick = best_release(releases, game, platform,
                           profile=profile, blocklist=self.blocklist,
                           parts=asked, preferred_group=favoured,
                           dat_entry=dat_entry)
        scored = sorted(
            ((score(r, game, platform, profile=profile, parts=asked,
                    preferred_group=favoured, dat_entry=dat_entry), r)
             for r in releases),
            key=lambda pair: (pair[0] <= 0, protocol_rank(pair[1], profile), -pair[0]))
        # Which indexers actually contributed, and how many of their results
        # survived scoring. This is the question you have when a tracker you
        # just configured does not seem to be doing anything: "0 of 30 kept"
        # is a scoring problem, absent from the list entirely is a search or
        # credential problem, and the two need different fixes.
        by_indexer: dict[str, dict] = {}
        for s, r in scored:
            row = by_indexer.setdefault(
                r.indexer or "(unknown)", {"found": 0, "kept": 0, "private": r.private})
            row["found"] += 1
            if s > 0:
                row["kept"] += 1

        return {
            "game": game,
            "platform": platform.slug if platform else None,
            # A name that resolves to nothing is searched without any platform
            # evidence, which quietly changes what the scores mean. Saying so
            # separates "I asked for no platform" from "I asked for psx and it
            # was not recognised" -- the second is a supported-platform question,
            # since only cartridge systems are modelled.
            "unknown_platform": platform_name if platform_name and not platform else None,
            "found": len(releases),
            "rejected": sum(1 for s, _ in scored if s <= 0),
            "private_found": sum(1 for _, r in scored if r.private),
            "best": asdict(pick) if pick else None,
            "indexers": by_indexer,
            "top": [{"title": r.title, "score": s, "seeders": r.seeders,
                     "indexer": r.indexer, "private": r.private}
                    for s, r in scored[:5]],
        }

    def _hub_enabled(self) -> bool:
        """Whether the hub acquisition lane is wired up.

        Both halves are required: an enabled plugin that declares `search`
        (something to ask) and a configured ROM Hub download client
        (somewhere to stage what comes back). Results that cannot be grabbed
        are noise on a search page, so the lane stays quiet until both exist.
        """
        if not any(getattr(c, "protocol", "") == "hub"
                   and getattr(c, "configured", False)
                   for c in self.clients):
            return False
        return bool(hub.searchable_plugins())

    def _selective_torrent_client(self):
        """Choose a configured torrent client that can select one exact file."""
        return pick_client("torrent", [
            client for client in self.clients
            if isinstance(client, QBittorrent) or getattr(client, "supports_selective", False)
            or getattr(client, "selects_collection_files", False)
        ])

    def _minerva_search_ready(self, searchable: list[str]) -> bool:
        """MiNERVA can search and grab with a selective torrent client alone."""
        return ("minerva-archive" in searchable
                and self._selective_torrent_client() is not None)

    def _repacks_search_ready(self, searchable: list[str]) -> bool:
        """FitGirl & DODI Repacks can search and grab with any configured torrent client."""
        return ("repacks" in searchable
                and pick_client("torrent", self.clients) is not None)

    def _hub_releases(self, game: str, platform=None, *,
                      only: str | tuple[str, ...] | None = None) -> list:
        """Turn ROM Hub search rows into releases for the shared grab flow.

        Magnet rows from ordinary torrent plugins use the configured torrent
        client. MiNERVA rows carry one exact path inside a collection torrent;
        ROMarr preserves that path and requires qBittorrent to pause the new
        torrent, verify the path, deselect every other file, and only then
        resume. Rows missing the resolved magnet or exact path are omitted
        rather than offered as a full-collection download.

        Non-torrent plugin rows keep their hub download URL and are fetched
        through ROM Hub's bounded FetchPlan lane.
        """
        if only is None and not self._hub_enabled():
            searchable = hub.searchable_plugins()
            ready: list[str] = []
            if self._minerva_search_ready(searchable):
                ready.append("minerva-archive")
            if self._repacks_search_ready(searchable):
                ready.append("repacks")
            if not ready:
                return []
            only = ready[0] if len(ready) == 1 else tuple(ready)
        from .selection import Release
        try:
            search_options = {"only": only} if only else {}
            rows, err = hub.search(game, platform=platform.slug if platform else None,
                                   **search_options)
        except Exception as exc:
            log.warning("rom hub search failed for %r: %s", game, exc)
            return []
        if err:
            log.warning("rom hub search warning: %s", err)
            if not rows:
                return []
        # Magnet-bearing rows get their plugin's `torrent` capability run
        # over them first -- host-gated, tracker-augmented. One grouped pass,
        # never one subprocess per row; see hub.resolve_torrents.
        try:
            rows = hub.resolve_torrents(rows)
        except Exception as exc:  # defensive: resolution must never kill a search
            log.warning("hub torrent resolution failed: %s", exc)
        out = []
        for row in rows:
            if not row.get("title"):
                continue
            plugin_slug = str(row.get("plugin") or "")
            if only is not None and (plugin_slug != only if isinstance(only, str) else plugin_slug not in only):
                continue
            if plugin_slug in hub.NON_GAME_PLUGINS:
                # Guides, videos, mods and tools are not the game.
                continue
            extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
            if str(extra.get("downloadable") or "") == "browser":
                # Arcade Punks and The ROM Depot: the download needs the
                # member's own browser session, so the Hub cannot fetch it
                # and a grab would only ever fail. Shown on the plugin's
                # card instead.
                continue
            is_minerva = plugin_slug == "minerva-archive"
            magnet = str(row.get("magnet") or "")
            file_path = str(extra.get("path") or "")
            if is_minerva:
                # MiNERVA results are individual files in a collection
                # torrent. If either the resolved magnet or exact source path
                # is missing, omit the result rather than offer the whole set.
                if not magnet.startswith("magnet:") or not file_path:
                    continue
                out.append(Release(
                    title=row["title"],
                    size=int(row.get("size_bytes") or 0),
                    seeders=1,
                    categories=(1000,),
                    download_url=magnet,
                    protocol="torrent",
                    indexer=f"hub:{plugin_slug}",
                    info_url=str(row.get("url") or ""),
                    torrent_file_path=file_path,
                    content_kind=collection_content_kind(file_path),
                    file_selection_required=True,
                ))
                continue
            if magnet.startswith("magnet:"):
                out.append(Release(
                    title=row["title"],
                    size=int(row.get("size_bytes") or 0),
                    # A torrent source publishes no seeder count; the same
                    # reasoning as the RSS and MiNERVA drivers: 0 reads as
                    # "dead" to the scorer, and unknown is not dead.
                    seeders=1,
                    categories=(1000,),
                    download_url=magnet,
                    protocol="torrent",
                    indexer=f"hub:{plugin_slug or 'plugin'}",
                    info_url=str(row.get("url") or ""),
                ))
                continue
            out.append(Release(
                title=row["title"],
                size=int(row.get("size_bytes") or 0),
                seeders=0,
                # A result from a game source (NON_GAME_PLUGINS are skipped
                # above) is a game. 1000 is the console range the scorer accepts;
                # inventing a category would make `is_game_release` reject
                # every row the Hub returned.
                categories=(1000,),
                download_url=hub.encode_result(row),
                protocol="hub",
                indexer=f"hub:{row.get('plugin') or 'plugin'}",
                info_url=str(row.get("url") or ""),
            ))
        return out

    def _search_releases(self, game: str, platform) -> list:
        """Find releases for a game, favouring recall over a tidy query.

        ``platform`` may be None (a search with no platform chosen): then only
        the bare title is asked, of every source.

        Searching "<game> <platform.name>" alone was far too narrow: indexers
        match the whole string, and almost no release is named "Super Metroid
        Super Nintendo". A real search returned 21 releases; the qualified one
        returned 4, none usable -- so a game that was plainly available was
        reported as missing.

        Both queries are run and the results merged. The qualified one still
        earns its place on ambiguous titles, where it surfaces the handful of
        releases that do name the system. Precision is not weakened by the
        wider net: score() already rejects a release naming a foreign system,
        one in the wrong category, or one too large to be a cartridge.
        """
        # Prowlarr plus every directly-configured indexer. One source failing
        # must never lose another's results -- an indexer that is down, rate
        # limited or mid-login is the normal case across a dozen trackers, not
        # an outage worth abandoning the search for.
        prowlarr = self.prowlarr
        sources: list[tuple[str, object]] = [("prowlarr", prowlarr)]
        sources += [(getattr(i, "name", "indexer"), i)
                    for i in getattr(self, "indexers", [])]
        timing_lock = threading.Lock()
        by_source: dict[str, dict] = {}

        def record_timing(label: str, elapsed_ms: int, count: int) -> None:
            with timing_lock:
                entry = by_source.setdefault(label, {"source": label, "ms": 0, "found": 0})
                entry["ms"] = max(entry["ms"], elapsed_ms)
                entry["found"] += count

        def search_term(term):
            """Query all captured indexer sources for one search string."""
            releases = []
            with ExitStack() as sessions:
                for label, source in sources:
                    client = source
                    t0 = time.monotonic()
                    try:
                        if isinstance(source, Prowlarr) or getattr(source, "_owns_session", False):
                            client = copy(source)
                        if getattr(source, "_owns_session", False):
                            client._session = sessions.enter_context(requests.Session())
                        if isinstance(client, Prowlarr) and source is prowlarr:
                            client._privacy = privacy
                        found = list(client.search(term) or [])
                        releases.extend(found)
                        record_timing(label, int((time.monotonic() - t0) * 1000), len(found))
                    except Exception as err:
                        record_timing(label, int((time.monotonic() - t0) * 1000), 0)
                        log.warning("%s search failed for %r: %s", label, term, err)
            return releases

        def timed_hub():
            t0 = time.monotonic()
            try:
                found = list(self._hub_releases(game, platform) or [])
            except Exception:
                record_timing("rom-hub", int((time.monotonic() - t0) * 1000), 0)
                raise
            record_timing("rom-hub", int((time.monotonic() - t0) * 1000), len(found))
            return found

        # Enabled ROM Hub plugins are searched alongside the indexers: the
        # same titles, scored by the same rules, grabbable from the same
        # Interactive Search page. One query, not per-term: the Hub's own
        # fan-out already merges every plugin's answer for it.
        with ThreadPoolExecutor(max_workers=3) as pool:
            hub_search = pool.submit(timed_hub)
            privacy = {}
            if isinstance(prowlarr, Prowlarr) and prowlarr._config.base_url:
                try:
                    privacy = prowlarr._private_ids()
                except Exception as err:
                    log.warning("prowlarr privacy lookup failed: %r", err)
            searches = [pool.submit(search_term, game), hub_search]
            if platform is not None:
                searches.insert(1, pool.submit(search_term, f"{game} {platform.name}"))
        seen: set[tuple[str, str]] = set()
        merged = []
        for search in searches:
            try:
                releases = search.result()
            except Exception as err:
                log.warning("release search task failed: %r", err)
                continue
            for release in releases:
                key = (release.title, release.download_url)
                if key not in seen:
                    seen.add(key)
                    merged.append(release)
        self._last_search_timings = sorted(by_source.values(), key=lambda x: -x["ms"])
        return merged

    def _preferred_group(self, game: str, platform) -> str:
        """The release group the Wanted entry for this game favours, or ""."""
        if platform is None:
            return ""
        return self.store.preferred_group(game, platform.slug)

    def _request_parts(self, game: str, platform, parts=None):
        """What a request wants (base, update, DLC) on a package platform; None elsewhere.

        Explicit `parts` win (and raise ValueError when invalid). Otherwise
        the Wanted entry's parts count, and failing that the game alone.
        """
        if platform is None or platform.slug not in PACKAGE_PLATFORMS:
            return None
        if parts is not None:
            return normalise_parts(parts)
        key = game.casefold()
        item = next((w for w in list(self.store.wanted)
                     if w.platform == platform.slug and w.game.casefold() == key and w.parts), None)
        if item is None:
            return DEFAULT_PARTS
        try:
            return normalise_parts(item.parts)
        except ValueError:   # a hand-edited state file
            return DEFAULT_PARTS

    def request(self, game: str, platform_name: str, external_request_id: str = "",
                parts=None) -> dict:
        """Request a game. If external_request_id is set, the row is tracked.

        The same search, scoring, and handoff pipeline answers an internal
        request and an external one (Cartridge). The ``id`` the
        request was issued with is threaded into the ``QueueItem`` so
        state can be reconciled across a restart. Returns ``ok`` on
        handoff, or error string.
        """
        platform = resolve(platform_name)
        if platform is None:
            return {"ok": False, "error": f"unknown platform: {platform_name!r}"}
        try:
            asked = self._request_parts(game, platform, parts)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        # Only a request that named its parts rewrites the Wanted entry's.
        keep = asked if parts is not None else None

        releases = self._search_releases(game, platform)
        pick = best_release(releases, game, platform,
                           profile=self.profile_for(platform), blocklist=self.blocklist,
                           parts=asked, preferred_group=self._preferred_group(game, platform),
                           dat_entry=self._dat_entry_for(platform))
        if pick is None:
            item = QueueItem(game, platform.slug, "", 0, "failed",
                             f"no usable release among {len(releases)} result(s)",
                             external_request_id=external_request_id)
            self.store.enqueue(item)
            self.store.want(game, platform.slug, parts=keep)
            self.store.note_failure(game, platform.slug, item.detail)
            self.store.record(Event(kind="failed", game=game, platform=platform.slug,
                                    detail=item.detail))
            if external_request_id:
                self.store.update_seerr_request(external_request_id,
                                                error=item.detail, status="failed")
            return {"ok": False, "error": item.detail}

        if not pick.download_url:
            # The release's own fault, and worth retiring: nothing about the
            # next sweep would choose differently, so without the blocklist
            # this result is picked again every twelve hours forever.
            item = QueueItem(game, platform.slug, pick.title, pick.seeders, "failed",
                             "release offers no usable download link",
                             release_id=release_id(pick),
                             indexer=getattr(pick, "indexer", ""),
                             size=getattr(pick, "size", 0),
                             release_fault=True,
                             external_request_id=external_request_id)
            self.store.enqueue(item)
            self.store.want(game, platform.slug, parts=keep)
            self.store.note_failure(game, platform.slug, item.detail)
            self.store.record(Event(kind="failed", game=game, platform=platform.slug,
                                    release=pick.title, detail=item.detail))
            if external_request_id:
                self.store.update_seerr_request(external_request_id,
                                                error=item.detail, status="failed")
            return {"ok": False, "error": item.detail}

        return self.grab(pick, game, platform.slug,
                          external_request_id=external_request_id, parts=asked)

    def _reserve_automatic_grab(self, game: str, platform_slug: str):
        """Reserve one game's automatic handoff without holding the lock over
        indexer or download-client I/O."""
        key = (game.strip().casefold(), platform_slug.strip().casefold())
        with self._lock:
            if key in self._automatic_grab_reservations:
                return None
            if any(q.game.strip().casefold() == key[0]
                   and q.platform.strip().casefold() == key[1]
                   and q.state in ("queued", "grabbed", "import-review")
                   for q in self.queue):
                return None
            self._automatic_grab_reservations.add(key)
        return key

    def _automatic_request(self, game: str, platform_name: str,
                           external_request_id: str = "") -> dict:
        """Request a replacement from a background sweep at most once."""
        platform = resolve(platform_name)
        if platform is None:
            return self.request(game, platform_name, external_request_id)
        key = self._reserve_automatic_grab(game, platform.slug)
        if key is None:
            return {"ok": False, "skipped": True,
                    "error": "a download is already in flight"}
        try:
            if external_request_id:
                return self.request(game, platform.slug,
                                    external_request_id=external_request_id)
            return self.request(game, platform.slug)
        finally:
            with self._lock:
                self._automatic_grab_reservations.discard(key)

    def _automatic_grab(self, pick, game: str, platform_slug: str) -> dict:
        """Hand an RSS-selected release off only if no download is in flight."""
        key = self._reserve_automatic_grab(game, platform_slug)
        if key is None:
            return {"ok": False, "skipped": True,
                    "error": "a download is already in flight"}
        try:
            return self.grab(pick, game, platform_slug)
        finally:
            with self._lock:
                self._automatic_grab_reservations.discard(key)

    def _remember_collection_owners(self):
        from .retained_collection import owner_records
        ledger = self.store.settings.setdefault("retained_collection_owners", [])
        known = {r.get("download_id") for r in ledger}
        changed = False
        for record in owner_records(self.store.queue):
            if record["download_id"] not in known:
                ledger.append(record)
                known.add(record["download_id"])
                changed = True
        if changed:
            self.store.save()

    def _retained_owners_readonly(self, items: list[QueueItem] | None = None) -> list[dict]:
        """Return retained-collection ownership records without mutating or saving store state."""
        from .retained_collection import owner_records
        ledger = list(self.store.settings.get("retained_collection_owners", []))
        known = {r.get("download_id") for r in ledger}
        queue_items = self.queue if items is None else items
        return ledger + [
            record for record in owner_records(queue_items)
            if record["download_id"] not in known
        ]

    def _retained_owners(self):
        self._remember_collection_owners()
        return list(self.store.settings.get("retained_collection_owners", []))

    def grab(self, pick, game: str, platform_slug: str, *, manual: bool = False,
             external_request_id: str = "", parts=None) -> dict:
        # Serialize collection mutations through durable queue persistence.
        if getattr(pick, "file_selection_required", False):
            with self._collection_lock:
                return self._grab_impl(pick, game, platform_slug, manual=manual,
                                       external_request_id=external_request_id, parts=parts)
        return self._grab_impl(pick, game, platform_slug, manual=manual,
                               external_request_id=external_request_id, parts=parts)

    def _grab_impl(self, pick, game: str, platform_slug: str, *, manual: bool = False,
                   external_request_id: str = "", parts=None) -> dict:
        """Hand one release to a download client and record what happened.

        Shared by the automatic path and the Search page, deliberately: a
        release chosen by hand must be queued, recorded and fulfilled exactly
        like one the scorer picked, or Activity and Wanted start disagreeing
        with each other depending on how a game was requested.
        """
        platform = resolve(platform_slug) if isinstance(platform_slug, str) else None
        if platform is None:
            return {"ok": False,
                    "error": "Select a valid platform and search again before grabbing. "
                             "A download without a platform cannot be imported."}
        platform_slug = platform.slug
        refusal = collection_content_refusal(pick)
        if refusal:
            return {"ok": False, "error": refusal}
        try:
            asked = self._request_parts(game, platform, parts)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        client = pick_client(pick.protocol, self.clients)
        if (getattr(pick, "private", False) and isinstance(client, TorBox)
                and not client.allows_private_torrents):
            # Prefer a configured client that permits private trackers. If there
            # is none, keep TorBox so the grab reports the policy refusal.
            client = pick_client(pick.protocol, [
                c for c in self.clients
                if not isinstance(c, TorBox) or c.allows_private_torrents
            ]) or client
        if pick.protocol == "torrent" and getattr(pick, "file_selection_required", False):
            selective = self._selective_torrent_client()
            if selective is not None:
                client = selective
        if client is None and getattr(pick, "mirrors", ()):
            # A Hydra row offers its other links too: with no client for the
            # magnet, a mirror the file-host route can fetch still gets it.
            route = pick_client("hoster", self.clients)
            if route is not None:
                pick = dataclasses.replace(pick, protocol="hoster",
                                           download_url=pick.mirrors[0],
                                           mirrors=tuple(pick.mirrors[1:]))
                client = route
        if client is None:
            # Not the release's fault -- blocklisting it here would punish a
            # perfectly good torrent because the operator has not set up a
            # client yet, and the block would outlive the mistake.
            item = QueueItem(game, platform_slug, pick.title, pick.seeders, "failed",
                             f"no download client configured for {pick.protocol}",
                             release_id=release_id(pick),
                             indexer=getattr(pick, "indexer", ""),
                             size=getattr(pick, "size", 0),
                             external_request_id=external_request_id)
            self.store.enqueue(item)
            self.store.want(game, platform_slug)
            self.store.note_failure(game, platform_slug, item.detail)
            self.store.record(Event(kind="failed", game=game, platform=platform_slug,
                                    release=pick.title, detail=item.detail))
            if external_request_id:
                self.store.update_seerr_request(external_request_id,
                                                error=item.detail, status="failed")
            return {"ok": False, "error": item.detail}

        if isinstance(client, (QBittorrent, Transmission)):
            with self._collection_source_lock:
                return self._submit_grab(client, pick, game, platform_slug, manual, external_request_id, asked)
        return self._submit_grab(client, pick, game, platform_slug, manual, external_request_id, asked)

    def _submit_grab(self, client, pick, game, platform_slug, manual, external_request_id, asked=None):
        """Submit to the selected client and persist the queue ownership."""
        # The title travels with the release for the clients that can carry
        # it: the import sweep matches a finished download to its queue row by
        # that title, and a file named by the site it came from would never
        # match. See downloaders.hand_off.
        # The peer may have cancelled while the search ran; the store says so
        # by refusing the dispatching claim, and nothing is handed off.
        if (external_request_id
                and not self.store.mark_seerr_dispatching(external_request_id)):
            return {"ok": False, "error": "the request was cancelled"}
        failure_detail = f"{client.name} rejected the release"
        release_fault = True
        required_file = bool(getattr(pick, "file_selection_required", False))
        selected_file = str(getattr(pick, "torrent_file_path", "") or "")
        local_fetch = getattr(self.prowlarr, "is_prowlarr_download_url", None)
        supports_selective = isinstance(client, QBittorrent) or bool(
            getattr(client, "supports_selective", False)
            or getattr(client, "selects_collection_files", False))
        supports_torrent_file = isinstance(client, QBittorrent) or bool(
            getattr(client, "supports_torrent_file", False))
        if (isinstance(client, TorBox) and getattr(pick, "private", False)
                and not client.allows_private_torrents):
            ok, download_id = False, ""
            release_fault = False
            failure_detail = "TorBox private tracker uploads are disabled."
        elif required_file and not selected_file:
            ok, download_id = False, ""
            release_fault = False
            failure_detail = "the source did not provide the exact file path"
        elif required_file and not supports_selective:
            ok, download_id = False, ""
            release_fault = False
            failure_detail = (
                f"{getattr(client, 'name', 'this download client')} cannot pick one file out of "
                "a collection torrent; use qBittorrent, TorBox, Real-Debrid or Standalone MDM CLI "
                "for this source")
        elif required_file:
            ok = client.add_magnet_selective(
                pick.download_url, selected_file, owned_selections=self._retained_owners())
            download_id = client.last_job_id if ok else ""
            release_fault = False
            if not ok:
                failure_detail = (client.last_error or
                                  "could not select the exact file")
        elif ((supports_torrent_file or getattr(client, "magnet_only", False))
                and callable(local_fetch)
                and local_fetch(pick.download_url)):
            # Prowlarr's authenticated URL is LAN-only and contains its API
            # key. Fetch it here, then upload only the .torrent bytes to the
            # download client; never give an external client that URL.
            try:
                torrent = self.prowlarr.fetch_torrent(pick.download_url)
            except ProwlarrDownloadError as err:
                ok, download_id = False, ""
                release_fault = False
                failure_detail = str(err)
            else:
                # Prowlarr may answer a .torrent request with a terminal magnet
                # redirect. Keep the safe local fetch path, then pass that URI
                # to the client instead of treating it as torrent bytes.
                if isinstance(torrent, str):
                    ok = client.add(torrent)
                elif supports_torrent_file:
                    ok = client.add_torrent_file(torrent)
                else:
                    ok = False
                download_id = (getattr(client, "last_job_id", "") or "") if ok else ""
                release_fault = False
                if not ok:
                    client_label = getattr(client, "display_name", getattr(client, "name", "Download client"))
                    failure_detail = (
                        f"{client_label} requires a magnet; Prowlarr returned a torrent file"
                        if not isinstance(torrent, str) and not supports_torrent_file
                        else (getattr(client, "last_error", "")
                              or f"{client_label} did not confirm the torrent")
                    )
        elif getattr(client, "protocol", "") == "hoster":
            # Every link the source listed, best first: a file host no route
            # can take falls through to the next instead of failing the grab.
            ok = client.add(pick.download_url, name=pick.title,
                            mirrors=getattr(pick, "mirrors", ()))
            download_id = client.last_job_id if ok else ""
            release_fault = False
            if not ok:
                failure_detail = client.last_error or failure_detail
        else:
            ok, download_id = hand_off_with_id(client, pick.download_url,
                                               name=pick.title)
            if not ok and isinstance(client, TorBox):
                release_fault = False
                failure_detail = client.last_error or failure_detail
            if not ok and type(client) is Transmission and pick.download_url.lower().startswith("magnet:"):
                from .retained_collection import magnet_hash
                try:
                    release_fault = not magnet_hash(pick.download_url)
                except ValueError:
                    release_fault = True
        item = QueueItem(game, platform_slug, pick.title, pick.seeders,
                         "grabbed" if ok else "failed",
                         "" if ok else failure_detail,
                         release_id=release_id(pick),
                         indexer=getattr(pick, "indexer", ""),
                         size=getattr(pick, "size", 0),
                         release_fault=release_fault if not ok else False,
                         external_request_id=external_request_id,
                         download_id=download_id,
                         download_client=getattr(client, "romarr_id", ""),
                         manual=manual,
                         parts=list(asked) if asked and asked != DEFAULT_PARTS else [],
                         file_selection_required=required_file,
                         selected_file=(getattr(client, "last_selected_file", {})
                                        if required_file and ok else {}),
                         retained_torrent_hash=(getattr(client, "last_retained_hash", "")
                                                if required_file else ""))
        self.store.enqueue(item)
        if ok and required_file:
            self._remember_collection_owners()
        if ok:
            if external_request_id:
                self.store.update_seerr_request(external_request_id,
                                                status="downloading")
            self.store.record(Event(kind="grabbed", game=game, platform=platform_slug,
                                    release=pick.title, seeders=pick.seeders,
                                    size=getattr(pick, "size", 0),
                                    indexer=getattr(pick, "indexer", ""),
                                    detail="chosen by hand" if manual else ""))
            # The message other tools cannot send: what the scorer weighed.
            # A failure to explain must never fail the grab it explains.
            try:
                reasons = judge(pick, game, resolve(platform_slug),
                                profile=self.profile_for(platform_slug), parts=asked,
                                preferred_group=self.store.preferred_group(
                                    game, platform_slug),
                                dat_entry=self._dat_entry_for(resolve(platform_slug))).why()
            except Exception:
                reasons = ()
            self.notify(grabbed(pick.title, platform_slug,
                                getattr(pick, "indexer", ""), reasons,
                                external_request_id=external_request_id))
        else:
            self.store.want(game, platform_slug)
            self.store.note_failure(game, platform_slug, item.detail)
            self.store.record(Event(kind="failed", game=game, platform=platform_slug,
                                    release=pick.title, detail=item.detail))
            if external_request_id:
                self.store.update_seerr_request(external_request_id,
                                                error=item.detail, status="failed")
        result = {"ok": ok, "release": pick.title, "seeders": pick.seeders}
        if not ok:
            result["error"] = failure_detail
        return result

    def grab_arcade_punks(self, url: str, game: str = "", platform_slug: str = "") -> dict:
        """Send one pasted Arcade Punks link to the client that can take it.

        NZB zips go to the Usenet client, .torrent links to the torrent
        client, Mega and Rapidgator links to a debrid service. With a
        platform (given, or read from an Atomiswave-style title) the job is
        queued like any grab and imported when it finishes. A whole build has
        no platform to import into, so it is downloaded and recorded only.
        """
        from . import arcade_punks
        try:
            link = arcade_punks.classify(url)
        except arcade_punks.LinkError as err:
            return {"ok": False, "error": str(err)}
        lane = arcade_punks.ArcadePunksLane(self.clients)
        if lane.target(link.kind) is None:
            return {"ok": False, "kind": link.kind, "error": arcade_punks.no_client(link.kind)}
        label = arcade_punks.job_name(link)
        pack = arcade_punks.parse_pack(game or link.name)
        game = str(game or pack.game or label).strip()[:200]
        platform = None
        if platform_slug:
            platform = resolve(platform_slug)
            if platform is None:
                return {"ok": False, "error": f"unknown platform: {platform_slug!r}"}
        elif pack.platform:
            platform = resolve(pack.platform)
        out = {"kind": link.kind, "release": label, "pack": pack.as_dict()}
        if platform is None:
            ok = lane.add(link.url, name=label)
            if not ok:
                return {**out, "ok": False, "error": lane.last_error}
            self.store.record(Event(
                kind="grabbed", game=game, platform="", release=label,
                indexer=f"arcade-punks:{link.kind}",
                detail=f"sent to {lane.delegate_name}; download only, not imported "
                       "(no platform)"))
            return {**out, "ok": True, "queued": False, "client": lane.delegate_name}
        pick = Release(title=label, size=0, seeders=0, categories=(1000,),
                       download_url=link.url, protocol=lane.protocol,
                       indexer=f"arcade-punks:{link.kind}")
        result = self._submit_grab(lane, pick, game, platform.slug, True, "", None)
        if not result.get("ok") and lane.last_error:
            result["error"] = lane.last_error
        return {**out, **result, "queued": bool(result.get("ok")),
                "platform": platform.slug, "client": lane.delegate_name}

    # -- interactive search -------------------------------------------------
    #
    # The scorer is opinionated, and every opinion in it is one somebody may
    # disagree with. Radarr and Sonarr both answer this the same way: show the
    # candidates, show why each was ranked where it was, and let a human take
    # one. Without it, a wrong pick is a bug report; with it, it is a click.

    # How many searches to keep grabbable at once. Small on purpose: this is a
    # handle for a button the user is looking at, not a cache.
    CANDIDATE_SEARCHES = 8

    def candidates(self, game: str, platform_name: str = "") -> dict:
        """Every release found, scored, with the reasoning shown.

        Download links are deliberately absent from the reply. Prowlarr's
        downloadUrl carries its API key in the query string, so it must never
        reach a browser -- the release is grabbed later by the id issued here,
        and the URL is looked up server-side.
        """
        platform = resolve(platform_name) if platform_name else None
        if platform_name and platform is None:
            return {"error": f"unknown platform: {platform_name!r}",
                    "game": game, "platform": None, "unknown_platform": platform_name,
                    "items": []}

        t_start = time.monotonic()
        timings: list[dict] = []
        self._last_search_timings = []
        try:
            if platform is None and not self.indexers:
                t0 = time.monotonic()
                p_rel = list(self.prowlarr.search(game) or [])
                timings.append({"source": "prowlarr", "ms": int((time.monotonic() - t0) * 1000),
                                "found": len(p_rel)})
                t1 = time.monotonic()
                h_rel = list(self._hub_releases(game, None) or [])
                timings.append({"source": "rom-hub", "ms": int((time.monotonic() - t1) * 1000),
                                "found": len(h_rel)})
                timings.sort(key=lambda x: -x["ms"])
                releases = p_rel + h_rel
            else:
                releases = self._search_releases(game, platform)
                timings = list(getattr(self, "_last_search_timings", []) or [])
        except Exception as err:
            log.warning("interactive search failed for %r: %s", game, err)
            return {"error": f"search failed: {type(err).__name__}",
                    "game": game, "platform": platform.slug if platform else None,
                    "items": []}
        elapsed_ms = int((time.monotonic() - t_start) * 1000)

        judged = []
        parts_for = {}   # one Wanted lookup per platform, not per release
        group_for = {}
        for r in releases:
            inferred = platform or infer_platform(r)
            plat_prof = self.profile_for(inferred)
            slug = inferred.slug if inferred is not None else ""
            if slug not in parts_for:
                parts_for[slug] = self._request_parts(game, inferred)
                group_for[slug] = self._preferred_group(game, inferred)
            judged.append((judge(r, game, inferred,
                                 profile=plat_prof, blocklist=self.blocklist,
                                 parts=parts_for[slug],
                                 preferred_group=group_for[slug],
                                 dat_entry=self._dat_entry_for(inferred)), r,
                           protocol_rank(r, plat_prof)))
        want_kind = release_classifier.wanted_kind(game)
        judged.sort(key=lambda row: (not row[0].accepted, row[2], -row[0].points,
                                     release_classifier.tie_rank(row[1].title, want_kind),
                                     row[1].size))

        key = f"{game}|{platform.slug if platform else ''}"
        held = {}
        items = []
        for n, (verdict, r, fallback_rank) in enumerate(judged):
            rid = f"{abs(hash((key, r.title, r.size, r.indexer))):x}{n:02d}"
            inferred = platform or infer_platform(r)
            plat_slug = inferred.slug if inferred is not None else ""
            held[rid] = (r, game, plat_slug)
            items.append({
                "id": rid,
                "title": r.title,
                "platform": plat_slug,
                "size": r.size,
                "seeders": r.seeders,
                "indexer": r.indexer,
                "protocol": r.protocol,
                "private": r.private,
                # The release's page on its indexer. Unlike download_url it
                # never carries a credential, so it is the one link the
                # browser may have.
                "info_url": getattr(r, "info_url", ""),
                "torrent_file_path": getattr(r, "torrent_file_path", ""),
                # Base game, update, DLC or a combined pack, where games have them.
                "package": package_class(r, game, inferred),
                # A second opinion from an offline model. It is never
                # scored; it only orders releases the rules scored the same.
                "kind": release_classifier.classify(r.title),
                "score": verdict.points,
                "accepted": verdict.accepted,
                "reasons": verdict.why() + (["Fallback download protocol"]
                                             if verdict.accepted and fallback_rank else []),
                "grabbable": bool(r.download_url) and not collection_content_refusal(r),
                "grab_refusal": collection_content_refusal(r),
            })

        with self._lock:
            self._candidates[key] = held
            # Bounded, and oldest-first: Python dicts keep insertion order, so
            # this drops the search the user is least likely to still be
            # looking at.
            while len(self._candidates) > self.CANDIDATE_SEARCHES:
                self._candidates.pop(next(iter(self._candidates)))

        return {
            "game": game,
            "platform": platform.slug if platform else None,
            "found": len(items),
            "accepted": sum(1 for i in items if i["accepted"]),
            "elapsed_ms": elapsed_ms,
            "timings": timings,
            "items": items,
        }

    # -- your own and your friends' libraries as search sources -------------
    #
    # An indexer finds a release somebody else uploaded. Before that, the
    # nearest copy is on your own disk, and the next nearest is on a ROMarr
    # you linked, which hands over the exact files with no download from the
    # internet. Interactive Search asks these first and shows them above
    # every indexer result.

    #: How long one search waits for all linked libraries together.
    LINKED_SEARCH_BUDGET = 10.0
    #: Rows kept from each library.
    LINKED_PER_SOURCE = 10

    def _linked_friend_rows(self, peer, game: str, slug: str) -> tuple[list[dict], str]:
        """One friend's rows that answer a search, with fetchability, or an error."""
        if peer.kind == "romm":
            shelf = self.friend_shelf(peer.peer_id, q=game, platform=slug, limit=100)
            if shelf.get("ok") and not shelf.get("items"):
                # RomM searches by substring, so "final fantasy 7" misses
                # "Final Fantasy VII". Ask again by the longest word.
                words = sorted((w for w in linked_search.tokens(game) if not w.isdigit()),
                               key=len, reverse=True)
                if words and len(words[0]) >= 4:
                    shelf = self.friend_shelf(peer.peer_id, q=words[0], platform=slug, limit=200)
            if not shelf.get("ok"):
                return [], str(shelf.get("error") or "did not answer")
            rows = [{**row, "fetchable": bool(row.get("downloadable"))}
                    for row in shelf.get("items") or []]
            return rows, ""
        shelf = self.friend_shelf(peer.peer_id, limit=1)
        if not shelf.get("ok"):
            return [], str(shelf.get("error") or "did not answer")
        cached = self._friend_shelves.get(peer.peer_id)
        rows = list(cached[0]) if cached else []
        access = str(shelf.get("access") or "")
        return [{**row, "fetchable": bool(row.get("fetchable")) or access == "fetch"}
                for row in rows], ("" if not shelf.get("stale")
                                   else str(shelf.get("error") or "showing their last list"))

    def linked_candidates(self, game: str, platform_name: str = "") -> dict:
        """Search your own library and every linked friend's for one game.

        Your own copies come first, then copies a friend lets you copy, then
        ones a friend only shows. Each friend's sharing settings decide what
        is listed and what can be copied: rows come only from what they
        share with you, and a copy is offered only where they allow it.
        """
        from concurrent.futures import ThreadPoolExecutor, wait

        game = str(game or "").strip()
        platform = resolve(platform_name) if platform_name else None
        if platform_name and platform is None:
            return {"error": f"unknown platform: {platform_name!r}", "items": []}
        if not game:
            return {"error": "game is required", "items": []}
        slug = platform.slug if platform else ""

        def canon(value) -> str:
            plat = resolve(str(value or ""))
            return plat.slug if plat is not None else str(value or "").strip().lower()

        items: list[dict] = []
        library, _, _ = self._library_cache
        mine = [g for g in (library or []) if self._is_local(g)]
        for points, g in linked_search.search(
                mine, game, title=lambda g: getattr(g, "name", ""),
                platform=slug, platform_of=self._slug_of, limit=self.LINKED_PER_SOURCE):
            items.append({
                "source": "library", "source_name": "Your library",
                "library_name": str(getattr(g, "source", "") or ""),
                "library_id": str(getattr(g, "library_id", "") or ""),
                "id": str(getattr(g, "id", "") or ""),
                "title": getattr(g, "name", ""), "platform": self._slug_of(g),
                "file_name": str(getattr(g, "file_name", "") or ""),
                "size": getattr(g, "size_bytes", None),
                "verified": bool(getattr(g, "verified", False)),
                "match": points, "have": True, "fetchable": False})

        owned = self._owned_keys()
        peers = [p for p in self.federation.peers.values()
                 if p.confirmed and p.url and p.kind in ("romarr", "romm")]
        checked, problems = [], []
        if peers:
            pool = ThreadPoolExecutor(max_workers=min(8, len(peers)),
                                      thread_name_prefix="linked-search")
            futures = {pool.submit(self._linked_friend_rows, p, game, slug): p for p in peers}
            done, late = wait(futures, timeout=self.LINKED_SEARCH_BUDGET)
            pool.shutdown(wait=False, cancel_futures=True)
            for future in late:
                problems.append({"friend": futures[future].name,
                                 "error": "did not answer in time"})
            for future in done:
                peer = futures[future]
                try:
                    rows, err = future.result()
                except Exception as exc:  # noqa: BLE001 - one friend must not sink the search
                    rows, err = [], f"could not be searched: {type(exc).__name__}"
                if err:
                    problems.append({"friend": peer.name, "error": err})
                if not rows and err:
                    continue
                checked.append(peer.name)
                for points, row in linked_search.search(
                        rows, game, platform=slug,
                        platform_of=lambda r: canon(r.get("platform")),
                        limit=self.LINKED_PER_SOURCE):
                    plat = canon(row.get("platform"))
                    title = str(row.get("title") or "")
                    items.append({
                        "source": "friend", "source_name": peer.name,
                        "peer_id": peer.peer_id, "kind": peer.kind,
                        "rom_id": str(row.get("rom_id") or ""),
                        "title": title, "platform": plat,
                        "year": row.get("year") or 0,
                        "verified": bool(row.get("verified")),
                        "match": points,
                        "have": (self._title_key(title), plat.casefold()) in owned,
                        "fetchable": bool(row.get("fetchable")) and bool(resolve(plat))})

        def rank(item):
            tier = (0 if item["source"] == "library"
                    else 3 if item["have"]
                    else 1 if item["fetchable"] else 2)
            return (tier, -item["match"], not item["verified"], item["title"].casefold())

        items.sort(key=rank)
        for n, item in enumerate(items):
            item["rank"] = n + 1
            item["action"] = ("open" if item["source"] == "library"
                              else "have" if item["have"]
                              else "copy" if item["fetchable"] else "want")
        return {"game": game, "platform": slug or None, "found": len(items),
                "friends": len(peers), "friends_checked": sorted(checked),
                "problems": problems, "items": items}

    @staticmethod
    def _accepts_timeout_arg(fn) -> bool:
        """Return True when `fn` declares an explicit `timeout` parameter."""
        try:
            return "timeout" in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False

    def _call_with_timeout(self, client, fn, timeout: float):
        """Run a completion probe within a wall-clock wait, capping to one in-flight probe per client."""
        lock = getattr(self, "_probe_lock", None)
        inflight = getattr(self, "_inflight_probes", None)
        if lock is None or inflight is None:
            lock = threading.Lock()
            inflight = {}
            self._probe_lock = lock
            self._inflight_probes = inflight
        key = id(client)
        with lock:
            existing = inflight.get(key)
            if existing is not None and existing[0] is client:
                entry = existing
                spawn = False
            else:
                entry = (client, threading.Event(), {})
                inflight[key] = entry
                spawn = True
        if spawn:
            def _runner():
                """Execute the client probe and publish its outcome to its single-flight entry."""
                _, done_ev, box = entry
                try:
                    box["value"] = fn()
                except BaseException as exc:
                    box["exc"] = exc
                finally:
                    with lock:
                        done_ev.set()
                        if inflight.get(key) is entry:
                            inflight.pop(key, None)

            threading.Thread(target=_runner, daemon=True).start()
        _, done_ev, box = entry
        if not done_ev.wait(timeout=max(0.01, float(timeout))):
            raise TimeoutError("client completed() probe timed out")
        if "exc" in box:
            raise box["exc"]  # type: ignore[misc]
        return box["value"]

    def _completed_queue_downloads(self, items, *, ownership=None, timeout: float | None = None):
        """Yield `(client, completed_rows)` for queue preview checks without fetch or repair writes."""
        if ownership is None:
            with self._lock:
                ownership = self._retained_owners_readonly(list(self.queue))
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        for client in self.clients:
            if not getattr(client, "configured", True):
                continue
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            budget_exhausted = remaining is not None and remaining <= 0
            try:
                if isinstance(client, QBittorrent) or getattr(client, "supports_selective", False):
                    if budget_exhausted:
                        continue
                    raw_timeout = getattr(getattr(client, "_config", None), "timeout", 5) or 5
                    probe_timeout = min(float(raw_timeout), self.QUEUE_PROBE_TIMEOUT)
                    if remaining is not None:
                        probe_timeout = min(probe_timeout, remaining)
                    bounded = max(0.01, probe_timeout)

                    def _probe_selective(c=client, pt=bounded):
                        """Query selective and general torrent completions within `pt`."""
                        local_deadline = time.monotonic() + pt
                        selective = c.selective_completed(
                            items,
                            ownership=ownership,
                            update_cache=False,
                            timeout=pt,
                        )
                        if deadline is not None:
                            left = local_deadline - time.monotonic()
                            if left <= 0:
                                return selective
                            next_timeout = max(0.01, min(pt, left))
                        else:
                            next_timeout = pt
                        try:
                            if isinstance(c, QBittorrent):
                                return selective + c.completed(repair=False, timeout=next_timeout)
                            return selective + c.completed(timeout=next_timeout)
                        except Exception as exc:
                            log.warning("%s completed() failed: %s", getattr(c, "name", c), exc)
                            return selective

                    candidates = (
                        self._call_with_timeout(client, _probe_selective, bounded)
                        if deadline is not None else _probe_selective()
                    )
                elif isinstance(client, DebridClient):
                    if budget_exhausted:
                        candidates = client.completed(fetch=False, timeout=0.0)
                    else:
                        raw_timeout = getattr(getattr(client, "_config", None), "timeout", 5) or 5
                        probe_timeout = min(float(raw_timeout), self.QUEUE_PROBE_TIMEOUT)
                        if remaining is not None:
                            probe_timeout = min(probe_timeout, remaining)
                        bounded = max(0.01, probe_timeout)
                        try:
                            candidates = (
                                self._call_with_timeout(
                                    client,
                                    lambda c=client, pt=bounded: c.completed(fetch=False, timeout=pt),
                                    bounded,
                                )
                                if deadline is not None
                                else client.completed(fetch=False, timeout=bounded)
                            )
                        except TimeoutError as exc:
                            log.warning(
                                "%s completed() timed out; using cached files: %s",
                                getattr(client, "name", client),
                                exc,
                            )
                            candidates = client.completed(fetch=False, timeout=0.0)
                elif isinstance(client, (SiteDownloader, HubDownloader)):
                    candidates = client.completed(fetch=False)
                elif isinstance(client, Blackhole):
                    candidates = client.completed()
                else:
                    if budget_exhausted:
                        continue
                    completed_fn = getattr(client, "completed", None)
                    if not callable(completed_fn):
                        continue
                    raw_timeout = getattr(getattr(client, "_config", None), "timeout", 5) or 5
                    probe_timeout = min(float(raw_timeout), self.QUEUE_PROBE_TIMEOUT)
                    if remaining is not None:
                        probe_timeout = min(probe_timeout, remaining)
                    bounded = max(0.01, probe_timeout)
                    probe_call = (
                        (lambda fn=completed_fn, pt=bounded: fn(timeout=pt))
                        if self._accepts_timeout_arg(completed_fn)
                        else completed_fn
                    )
                    candidates = (
                        self._call_with_timeout(client, probe_call, bounded)
                        if deadline is not None else probe_call()
                    )
            except Exception as exc:
                log.warning("%s completed() failed: %s", getattr(client, "name", client), exc)
                continue
            yield client, [row for row in candidates
                           if not self._is_source_torrent(client, row)]

    def queue_rows(self) -> list[dict]:
        """Return queue items annotated with read-only `can_preview_import` flags."""
        with self._lock:
            items = list(self.queue)
            rows = [asdict(item) for item in items]
            ownership = self._retained_owners_readonly(items)
        pending = [item for item in items if item.state not in ("imported", "failed")]
        completed = (
            [(client, download)
             for client, downloads in self._completed_queue_downloads(
                 pending, ownership=ownership, timeout=self.QUEUE_PROBE_TIMEOUT)
             for download in downloads]
            if pending else []
        )
        for item, row in zip(items, rows):
            row["can_preview_import"] = row["state"] not in ("imported", "failed") and any(
                match_queue_item(
                    items,
                    download,
                    client_id=str(getattr(client, "romarr_id", "") or getattr(client, "config_id", "") or ""),
                    client_protocol=str(getattr(client, "protocol", "") or ""),
                ) is item
                and not download.get("_romarr_selection_error")
                for client, download in completed
            )
        from .queue_progress import annotate
        return annotate(self, rows)

    def queue_import_plan(self, index: int, body: dict) -> dict:
        """Build or confirm an interactive import plan for one queued release."""
        from .import_intent import preview_import, choose_import, queue_identity
        from .romm_bundle import decorate_preview, route_selection
        from .library import MissingArchiveTool
        from requests import RequestException
        import zipfile
        import subprocess
        with self._lock:
            items = list(self.queue)
            if not 0 <= index < len(items):
                return {"error": "no such queue item"}
            item = items[index]
            if item.state == "imported":
                return {"error": "this item has already imported"}
            ownership = self._retained_owners_readonly(items)
        platform = resolve(item.platform)
        target = self.library_for(item.platform) if platform else None
        if target is None:
            return {"error": "configure a platform and library first"}
        torrent = None
        source_client = None
        for client, candidates in self._completed_queue_downloads(
                [item], ownership=ownership, timeout=self.QUEUE_PROBE_TIMEOUT):
            client_id = str(getattr(client, "romarr_id", "") or getattr(client, "config_id", "") or "")
            client_protocol = str(getattr(client, "protocol", "") or "")
            for candidate in candidates:
                if match_queue_item(items, candidate, client_id=client_id, client_protocol=client_protocol) is item:
                    torrent = candidate
                    source_client = client
                    break
            if torrent is not None:
                break
        if torrent is None:
            return {"error": "download is not complete or cannot be found"}
        if torrent.get("_romarr_selection_error"):
            return {"error": torrent["_romarr_selection_error"]}
        raw_queue_path = str(torrent.get("content_path") or torrent.get("save_path", ""))
        client_maps = self._path_mappings_for(source_client, raw_queue_path)
        path = map_remote_path(raw_queue_path, client_maps)
        try:
            members = None
            if ((getattr(item, "file_selection_required", False) or getattr(item, "selected_file", None)
                    or "minerva" in item.indexer.lower())
                    and not getattr(source_client, "selects_collection_files", False)):
                # A debrid service hands back only the selected file, so its
                # folder is read like any other download.
                from .selective_import import selected_import_path
                path = selected_import_path(item, torrent, source_client, client_maps)
            else:
                members = mapped_download_members(path, torrent, client_maps)
            def build_preview(roles=None, selected=None):
                """The import preview, with package destinations from reviewed roles."""
                return preview_import(path, platform, self.library_root(target[0]),
                                      layout=self.library_layout(target[0]),
                                      platform_folders=self.platform_folders(target[0]),
                                      queue_identity=queue_identity(item),
                                      member_paths=members,
                                      switch_extras=bool(self.store.settings.get("switch_attach_extras", True)),
                                      package_folders=self._package_folders(target[0]),
                                      game_title=item.game, package_roles=roles,
                                      selected_primaries=selected)

            preview = build_preview()
            preview = decorate_preview(preview, platform, self.library_root(target[0]),
                                       kind=target[0].get("type", ""), layout=self.library_layout(target[0]),
                                       platform_folders=self.platform_folders(target[0]),
                                       translation=is_translation(str(torrent.get("name") or "")))
            intent = None
            if body.get("choices") is not None:
                intent = choose_import(preview, body.get("choices"), body.get("mode", "single"), body.get("existing_game", ""))
                routes = route_selection(preview, intent)
                if routes:
                    intent["routes"] = routes
                    preview["planned_destinations"] = {primary: str(Path(preview["platform_root"]) / route) for primary, route in routes.items()}
                elif preview.get("package_routing"):
                    from .import_intent import package_destinations, reviewed_roles, reviewed_selection
                    roles = reviewed_roles(intent)
                    chosen = reviewed_selection(intent) or []
                    # Rebuild unless the review kept every package and every role shown.
                    shown = {i["primary"]: i["role"] for i in preview["items"]}
                    unchanged = (len(chosen) == len(shown)
                                 and all(shown.get(k) == v for k, v in roles.items()))
                    planned = package_destinations(
                        preview if unchanged else build_preview(roles, chosen), intent)
                    intent["package_destinations"] = planned
                    preview["planned_destinations"] = planned

            if body.get("confirm"):
                if body.get("token") != preview["token"]:
                    return {"error": "download changed; refresh the preview before importing"}
                if intent is None:
                    raise ValueError("Select payloads before confirmation")
                if ((intent.get("routes") or intent.get("package_destinations"))
                        and body.get("reviewed_destinations") != preview.get("planned_destinations")):
                    raise ValueError("Review the final destination tree before confirming")
                with self._lock:
                    # Checked and saved under one lock with the sweep's
                    # reservation of an unpacked repack (`_unpack_repack`).
                    if id(item) in self._unpack_publishing:
                        return {"error": "this download is being imported from its "
                                         "unpacked files; refresh once the import finishes"}
                    if not any(q is item for q in self.queue) or item.state == "imported":
                        # A sweep imported the row, or removed it, while the
                        # preview was built outside this lock.
                        return {"error": "this download was imported or removed; "
                                         "refresh the queue"}
                    item.import_intent = intent
                    item.state = "grabbed"
                    item.detail = "Import selection saved; source download will be retained"
                    item.import_preview = preview
                self.store.save()
            return {"ok": True, "preview": preview}
        except (OSError, ValueError, RuntimeError, TypeError, MissingArchiveTool, RequestException, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
            return {"error": str(exc)}

    def queue_action(self, index: int, action: str) -> dict:
        """Act on one queue row: retry it, or forget it.

        The queue was a read-only list -- a download could sit "failed" with
        its reason shown and no way to do anything about it but edit the
        state file. Retry re-runs the request through the normal path;
        remove forgets a row that is done with (imported, or a failure you
        have read).
        """
        with self._lock:
            if not 0 <= index < len(self.queue):
                return {"ok": False, "error": "no such queue item"}
            item = self.queue[index]
        if action == "resume-retained":
            with self._collection_lock:
                client = next((c for c in self.clients if isinstance(c, QBittorrent)
                               and getattr(c, "romarr_id", "") == item.download_client), None)
                identity = item.selected_file or {"hash": item.retained_torrent_hash}
                if client is None or not identity.get("hash"):
                    return {"ok": False, "error": "retained collection identity is missing; review required"}
                try:
                    ok = client.resume_retained_collection(identity, self._retained_owners())
                except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                    return {"ok": False, "error": str(exc)}
                return {"ok": bool(ok), "message": "Retained torrent resumed. Retry the pending grab." if ok else "Downloader refused to resume"}
        if action == "remove":
            with self._lock:
                self.queue = [q for n, q in enumerate(self.queue)
                              if n != index]
            return {"ok": True, "removed": True}
        if action == "retry" and (item.import_intent or item.state in ("import-failed", "import-review")):
            item.state = "grabbed"
            self.store.save()
            return {"ok": True, "import_retry": True}
        if action == "retry":
            # Drop the stale row first so the retry's outcome is the only
            # one for this game, then run the same request a person would.
            with self._lock:
                self.queue = [q for n, q in enumerate(self.queue)
                              if n != index]
            return self.request(item.game, item.platform)
        return {"ok": False, "error": f"unknown action {action!r}"}

    def clear_queue(self, state: str = "") -> dict:
        """Empty the queue, or just the rows in one state.

        `clear_queue("failed")` is the common one: a sweep left twenty
        failures whose reason you have read, and removing them one by one is
        busywork.
        """
        with self._lock:
            before = len(self.queue)
            if state:
                self.queue = [q for q in self.queue if q.state != state]
            else:
                self.queue = []
            removed = before - len(self.queue)
        return {"ok": True, "removed": removed}

    def grab_candidate(self, release_id: str, platform_name: str = "") -> dict:
        """Grab one release the user picked out of a search."""
        found = None
        with self._lock:
            for held in self._candidates.values():
                if release_id in held:
                    found = held[release_id]
                    break
        if found is None:
            # Searches expire, and a stale button is not an error worth a 500.
            return {"ok": False, "error": "that search has expired -- run it again"}

        release, game, platform_slug = found
        if not release.download_url:
            return {"ok": False, "error": "release offers no usable download link"}
        chosen_raw = str(platform_name or platform_slug or "").strip()
        resolved = resolve(chosen_raw) if chosen_raw else infer_platform(release)
        if resolved is None:
            return {
                "ok": False,
                "needs_platform": True,
                "error": ("could not determine which platform this release "
                          "belongs to -- choose a platform and grab again"),
            }
        return self.grab(release, game, resolved.slug, manual=True)

    def download_clients(self) -> list[dict]:
        """Every client, what it speaks, and whether it answers.

        Reported for all of them rather than only the configured ones, because
        "SABnzbd: not configured" is the answer to "why was my usenet result
        refused" and hiding the row hides the answer.
        """
        out = []
        for c in self.clients:
            configured = getattr(c, "configured", True)
            out.append({
                "id": getattr(c, "config_id", None),
                "name": getattr(c, "display_name", getattr(c, "name", type(c).__name__)),
                "protocol": getattr(c, "protocol", ""),
                "url": getattr(c, "_config").base_url,
                "save_path": c._config.save_path if isinstance(c, HubDownloader) else "",
                "category": getattr(getattr(c, "_config"), "category", ""),
                "configured": configured,
                "ok": bool(configured and c.reachable()),
                # Set by the client during reachable() when it has something
                # to say beyond yes or no -- "the playwright driver is not
                # installed" is the difference between a fixable setup and an
                # inexplicable red dot.
                "detail": getattr(c, "detail", ""),
            })
        return out

    def browser_capability(self) -> dict:
        """Whether the browser download lane can run here, and why not.

        Its own report rather than a line on the status page because the
        answer is a setup instruction, and because it is legitimately absent:
        an install that only ever fetches plain URLs is complete, not broken.
        Reported for the configured client when there is one, and for a bare
        local launch when there is not, so the question can be asked before
        anybody adds a row.
        """
        from . import browser as browser_lane

        rows = [c for c in self.clients
                if getattr(c, "protocol", "") == "browser"]
        endpoint = getattr(getattr(rows[0], "_config", None), "base_url", "") if rows else ""
        available, reason = browser_lane.availability(endpoint)
        return {
            "configured": bool(rows),
            "available": available,
            "reason": reason,
            "endpoint": endpoint,
            "where": "remote" if endpoint else "this host",
            # Said out loud in the API, not only in the source: this lane
            # automates a real click on a real page and refuses everything
            # that would make it a bypass.
            "refuses": ["captchas", "bot-detection challenges",
                        "header spoofing", "logins ROMarr cannot pass"],
        }

    def mdm_capability(self) -> dict:
        """Report local/managed Mister Download Manager availability and clients."""
        rows = [c for c in self.clients
                if type(c).__name__ in ("MdmTorrentClient", "MdmDirectClient")]
        configured_path = next(
            (getattr(getattr(c, "_config", None), "cli_path", "") for c in rows
             if getattr(getattr(c, "_config", None), "cli_path", "")),
            "",
        )
        info = mdm.availability(configured_path, data_dir=self.store.path.parent)
        info["configured"] = bool(rows)
        from . import mdm_plugin
        info["plugin"] = mdm_plugin.status()
        info["usenet_builtin"] = any(
            type(c).__name__ == "BuiltinNzbClient" and getattr(c, "configured", False)
            for c in self.clients
        )
        return info

    def mdm_install(self, version: str = "") -> dict:
        """Download, SHA-256 verify, and install the companion MDM CLI locally."""
        clean_version = str(version or mdm.MDM_VERSION).strip()
        if not re.fullmatch(r"v?\d+\.\d+\.\d+", clean_version):
            raise ValueError("invalid MDM version format")
        with self._mdm_lock:
            result = mdm.install_mdm(
                target_dir=mdm.default_install_dir(self.store.path.parent),
                version=clean_version,
            )
            self.reload_clients()
            return result

    def scan_installation(self, path: Path) -> None:
        """Apply enabled malware scanners before publishing an emulator package."""
        findings, _ = scanners.scan(self.store.settings, self._env, path)
        if findings:
            raise ValueError("Emulator package was refused by an enabled malware scanner")

    def security_inspect(self, path: str, engine: str) -> dict:
        """Send one explicitly chosen shared file to the user's MWM or Arkana lab."""
        target = Path(path)
        # Inspection accepts the same paths as Manual Import and never runs samples.
        if not target.is_file() or target.is_symlink():
            raise ValueError("Choose a regular file visible to both ROMarr and MWM")
        commands = {"mwm": "lab_analyze", "arkana": "arkana_analyze"}
        if engine not in commands:
            raise ValueError("Choose MWM or Arkana")
        report = scanners.mwm_call(self.store.settings, self._env, commands[engine],
                                   {"path": str(target.resolve())})
        return {"engine": engine, "report": report,
                "note": "Arkana jobs can be followed in MWM's Malware Lab."}

    def ggrequestz(self) -> dict:
        """Whether GG Requestz is reachable, the way Seerr reports Radarr.

        A request front-end that cannot see its downloader is the single most
        confusing failure in this kind of stack -- requests appear to succeed
        and nothing ever arrives -- so the link is shown from this side too.
        """
        url = (self.ggrequestz_url or "").rstrip("/")
        if not url:
            return {"configured": False, "ok": False, "url": ""}
        try:
            import requests as _rq
            r = _rq.get(url, timeout=8, allow_redirects=False)
            # Behind SSO a 200 and a 302 to the login page both mean "it is
            # there"; only a connection failure means it is not.
            ok = r.status_code < 500
        except Exception as err:
            log.warning("ggrequestz unreachable: %s", err.__class__.__name__)
            ok = False
        return {"configured": True, "ok": ok, "url": url}

    def status(self) -> dict:
        """Everything the System status page reports on."""
        up = int(time.monotonic() - self._started)
        installed_channel = self._installed_update_channel()
        check = {}
        if (installed_channel not in (None, "stable")
                and self.store.settings.get("_update_last_success_installed_build_date")):
            check = self._update_check_view()
        return {
            "clients": self.download_clients(),
            "ggrequestz": self.ggrequestz(),
            "version": VERSION,
            "build": get_build_info(VERSION),
            "installed_channel": installed_channel,
            "installed_build_date": check.get("installed_build_date", ""),
            "installed_build_at": check.get("installed_build_at", ""),
            "prowlarr": bool(self.prowlarr._config.api_key),
            "prowlarr_url": self.store.settings.get("_prowlarr_url", ""),
            "qbittorrent": self.qbit.reachable(),
            "qbit_url": self.store.settings.get("_qbit_url", ""),
            "romm": self.romm.reachable(),
            "romm_url": self.store.settings.get("_romm_url", ""),
            "library": self.library.exists(),
            "library_path": str(self.library),
            "library_path_hint": self.path_hint(self.library),
            "libraries": self.libraries_status(),
            "platforms": len(PLATFORMS),
            # DAT verification is the thing that separates ROMarr from a
            # downloader, and the status page had no way to say whether it was
            # on. Get Started could therefore only ever report DATs as not set
            # up, not many were loaded.
            # Without a libarchive bsdtar, every 7z and rar import fails on a
            # format it cannot open -- which is how the disc platforms ship.
            # The live install this was found on had been missing it silently.
            "archive_tool": _archive_tool_path(),
            "dats": len(self._dats_now().dats),
            "dat_names": [d.name for d in self._dats_now().dats if d.name],
            "dat_games": sum(len(d.games) for d in self._dats_now().dats),
            "dats_loading": self.dats_status()["loading"],
            "titled": getattr(self, 'titled', None) and len(getattr(self, 'titled', TitleDBIndex()).titles) or 0,
            "play_routes": self.play_route_counts(),
            "stream_url": self.store.settings.get("_stream_url", ""),
            "retroarch_nci": self.retroarch_nci_status(),
            "moonlight": self.moonlight_status(),
            "clamav": self.clamav_status(),
            "events": len(self.store.events),
            "uptime": f"{up // 3600}h {(up % 3600) // 60}m",
        }

    @staticmethod
    def _dat_scan_limits() -> tuple[int, int]:
        """How far the DAT scan is allowed to go. Overridable for testing."""
        return DAT_SCAN_DEPTH, DAT_SCAN_MAX_ENTRIES

    @property
    def dats(self) -> DatIndex:
        """The loaded DAT index; waits while a background load is running.

        The loader itself and the constructing thread never wait (the loader
        has not started yet while the constructor runs), so neither can
        deadlock on it.
        """
        ready = self.__dict__.get("_dats_ready")
        if ready is not None and not ready.is_set():
            me = threading.get_ident()
            if me not in (self._dats_loader_ident, self._dats_constructor_ident):
                ready.wait()
        return self._dats

    @dats.setter
    def dats(self, value: DatIndex) -> None:
        self._dats = value
        # Every published selection counts; a rejected setup candidate is
        # never assigned, so it cannot cancel the startup load.
        self._dat_generation = self.__dict__.get("_dat_generation", 0) + 1

    def _dats_now(self) -> DatIndex:
        """The DAT index as it is right now, never waiting for a load."""
        return self.__dict__.get("_dats") or DatIndex()

    def dats_status(self) -> dict:
        """DAT state without waiting for it: for health and status pages."""
        ready = self.__dict__.get("_dats_ready")
        loading = ready is not None and not ready.is_set()
        index = self.__dict__.get("_dats")
        return {"loading": loading,
                "loaded": 0 if loading or index is None else len(index.dats)}

    def load_dats_in_background(self):
        """Load the DATs deferred by `ROMarr(defer_dats=True)` off-thread.

        Returns the thread, or None when there was nothing deferred.
        """
        if self._dats_ready.is_set():
            return None
        directory = self._deferred_dat_dir
        generation = self._deferred_dat_generation

        def run():
            self._dats_loader_ident = threading.get_ident()
            started = time.monotonic()
            try:
                with self._dat_reload_lock:
                    if self._dat_generation != generation:
                        # Setup chose DATs while this load waited its turn;
                        # that newer selection stands.
                        log.info("startup DAT load skipped: a newer DAT selection is active")
                        return
                    result = self._reload_dats(directory)
                log.info("DATs ready: %d loaded in %.1fs", result.get("loaded", 0),
                         time.monotonic() - started)
            except Exception:
                log.exception("DAT loading failed; verification answers unknown "
                              "until the DATs are reloaded")
            finally:
                self._dats_loader_ident = None
                self._dats_ready.set()

        self._dats_constructor_ident = None
        thread = threading.Thread(target=run, name="romarr-dat-load", daemon=True)
        thread.start()
        return thread

    def _dat_cache_dir(self) -> Path:
        return self.store.path.parent / "cache" / "dats"

    def _dat_record(self, cache_dir: Path, used: set, key: str, read) -> tuple:
        """One DAT's parsed record, from the cache when its source is unchanged.

        `key` names the source exactly (path, archive member, size, mtime), so
        an edited, replaced or re-downloaded DAT misses the cache and is parsed
        again. The cache is ROMarr's own data under its config directory; an
        unreadable or stale entry is simply re-parsed.
        """
        import hashlib
        import marshal

        from .dat import DAT_RECORD_FORMAT, parse_dat_record

        name = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:40] + ".bin"
        used.add(name)
        target = cache_dir / name
        try:
            fmt, cached_key, record = marshal.loads(target.read_bytes())
            if fmt == DAT_RECORD_FORMAT and cached_key == key:
                return record
        except (OSError, EOFError, ValueError, TypeError):
            pass
        record = parse_dat_record(read())
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(marshal.dumps((DAT_RECORD_FORMAT, key, record)))
            os.replace(tmp, target)
        except (OSError, ValueError):
            pass  # a read-only config only costs the next start its speed
        return record

    def reload_dats(self, directory: str = "") -> dict:
        with self._dat_reload_lock:
            return self._reload_dats(directory)

    def _reload_dats(self, directory: str = "", *, preserve_on_empty: bool = False) -> dict:
        """Load every DAT under `directory`.

        Optional and quiet. An operator with no DATs is the common case on
        day one, and it must not turn every import into an error -- the index
        simply answers `unknown`, which is a real verdict rather than a
        failure.

        Handles both standalone .dat/.xml files and .zip archives containing
        DAT files (NoIntro distributes their DATs as ZIP files).
        """
        import zipfile

        if not directory:
            if preserve_on_empty:
                return {"loaded": 0, "path": ""}
            self.store.settings["dat_path"] = ""
            self.store.settings["dat_catalog_platforms"] = {}
            self.dats = DatIndex()
            return {"loaded": 0, "path": ""}
        root = Path(directory)
        if not root.is_dir():
            if not preserve_on_empty:
                # An unavailable mounted directory is not a new selection:
                # preserve the operator's mapping until the mount returns.
                if str(directory) != str(self.store.settings.get("dat_path") or ""):
                    self.store.settings["dat_catalog_platforms"] = {}
                self.store.settings["dat_path"] = str(directory)
                self.dats = DatIndex()
            log.warning("DAT_PATH %s is not a directory", root)
            return {"loaded": 0, "path": str(root),
                    "error": f"{root} is not a directory"}
        found, stopped = _find_dats(root)
        loaded_by_name = {}
        cache_dir = self._dat_cache_dir()
        used: set = set()

        def keep(parsed, label: str) -> None:
            if parsed.games:
                key = parsed.name.casefold() or label.casefold()
                previous = loaded_by_name.get(key)
                if previous is None or _dat_version_key(parsed.version) > _dat_version_key(previous.version):
                    loaded_by_name[key] = parsed

        for path in found:
            try:
                st = path.stat()
                stamp = f"{path.resolve()}\0{st.st_size}\0{st.st_mtime_ns}"
                # Handle ZIP archives containing DAT files
                if path.suffix.lower() == ".zip":
                    try:
                        with zipfile.ZipFile(path, 'r') as zf:
                            # Look for .dat or .xml files inside the zip
                            dat_names = [n for n in zf.namelist()
                                         if n.lower().endswith(('.dat', '.xml'))
                                         and not n.startswith('__MACOSX/')
                                         and not n.startswith('.')]
                            for dat_name in dat_names:
                                def read(zf=zf, dat_name=dat_name):
                                    with zf.open(dat_name) as dat_file:
                                        return dat_file.read().decode('utf-8', errors='replace')
                                record = self._dat_record(cache_dir, used,
                                                          f"{stamp}\0{dat_name}", read)
                                keep(dat_from_record(record), dat_name)
                    except (zipfile.BadZipFile, OSError) as zip_err:
                        log.warning("could not read zip %s: %s", path, zip_err)
                        continue
                else:
                    # Regular .dat or .xml file
                    record = self._dat_record(
                        cache_dir, used, stamp,
                        lambda path=path: path.read_text(encoding="utf-8", errors="replace"))
                    keep(dat_from_record(record), path.name)
            except (OSError, ValueError) as exc:
                log.warning("could not read %s: %s", path, exc)
        # Entries for DATs that are gone or changed would only grow the cache.
        try:
            for stale in cache_dir.glob("*.bin"):
                if stale.name not in used:
                    stale.unlink(missing_ok=True)
        except OSError:
            pass
        index = DatIndex()
        for parsed in loaded_by_name.values():
            index.add(parsed)
        result = {"loaded": len(index.dats), "path": str(root),
                  "examined": len(found)}
        if stopped:
            result["truncated"] = stopped
            log.warning("DAT scan stopped early: %s", stopped)
        
        # Build the candidate index entirely off to the side. Setup may reject
        # an empty/unreadable selection without exposing it to import readers.
        if preserve_on_empty and not index.dats:
            return result
        # A new DAT directory has different provenance. Never carry an old
        # catalog/platform assertion into an unrelated source selection.
        if str(directory) != str(self.store.settings.get("dat_path") or ""):
            self.store.settings["dat_catalog_platforms"] = {}
        self.store.settings["dat_path"] = str(directory)
        self.dats = index
        log.info("loaded %d DAT(s) from %s", len(index.dats), root)

        # Also initialize TitleDB for Switch validation
        self.reload_titled()
        
        return result
    
    def reload_titled(self) -> dict:
        """Initialize TitleDB index for Nintendo Switch validation.

        TitleDB provides the title catalogue for Switch games since
        NoIntro/Redump publish no Switch DAT. Best-effort by design: the
        fetch is cached on disk under ROMARR_DATA/titledb and every failure
        mode degrades to an empty index that answers "not in database"
        rather than stopping startup. Names (a 90MB region file) stay off
        unless TITLED_NAMES=1 -- see titled.py for the reasoning.
        """
        with self._titled_lock:
            try:
                self.titled = build_titled_index(cache_dir=self.store.path.parent / "titledb")
                count = len(self.titled.titles) if self.titled else 0
                log.info("TitleDB index loaded with %d Switch title IDs", count)
                return {"loaded": count, "names": self.titled.names_loaded,
                        "status": "ok"}
            except Exception as exc:
                log.warning("TitleDB initialization failed: %s", exc)
                self.titled = TitleDBIndex()
                return {"loaded": 0, "status": "error", "error": str(exc)}

    def ensure_titled(self):
        """Lazily initialize metadata when a report finds actual Switch dumps."""
        with self._titled_lock:
            if not getattr(self, "titled", None):
                self.reload_titled()
            return self.titled

    def switch_updates(self, refresh=False, *, cached_only=False):
        """Bounded read-only report for the effective routed Switch shelves."""
        roots = self._switch_roots()
        key = tuple((slug, str(path)) for slug, path in roots.items())
        if not self._switch_lock.acquire(blocking=not cached_only):
            return {"ready": False, "games_with_gaps": 0}
        try:
            cached = self._switch_cache
            fresh = cached and cached[0] == key and time.monotonic() - cached[1] < 1800
            if cached_only and not fresh:
                return {"ready": False, "games_with_gaps": 0}
            if refresh or not fresh:
                payload = build_switch_report(roots, self.ensure_titled)
                self._switch_cache = (key, time.monotonic(), payload)
            else:
                payload = cached[2]
        finally:
            self._switch_lock.release()
        # A per-title ignore preference changes presentation, never the cached facts.
        with self._metadata_lock:
            raw_ignored = self.store.settings.get("ignored_dlc", [])
            ignored = {str(tid).lower() for tid in raw_ignored if isinstance(tid, str)} if isinstance(raw_ignored, list) else set()
        if cached_only:
            summary = dict(payload["summary"])
            summary["dlc_gaps"] = sum(d["tid"].lower() not in ignored for row in payload["items"] for d in row["dlc_missing"])
            summary["games_with_gaps"] = sum(row["update"] in ("missing", "outdated") or any(d["tid"].lower() not in ignored for d in row["dlc_missing"]) for row in payload["items"])
            return {"ready": True, **summary}
        import copy
        out = copy.deepcopy(payload)
        for row in out["items"]:
            row["dlc_ignored"] = [d for d in row["dlc_missing"] if d["tid"].lower() in ignored]
            row["dlc_missing"] = [d for d in row["dlc_missing"] if d["tid"].lower() not in ignored]
        out["summary"]["dlc_gaps"] = sum(len(r["dlc_missing"]) for r in out["items"])
        out["summary"]["games_with_gaps"] = sum(r["update"] in ("missing", "outdated") or bool(r["dlc_missing"]) for r in out["items"])
        out["ready"] = True
        return out

    def switch_ignore(self, body):
        """Save an explicit DLC-only preference; never acquire or alter files."""
        if not isinstance(body, dict) or not isinstance(body.get("ignored"), bool):
            raise ValueError("Supply a DLC title ID and boolean ignored")
        tid = str(body.get("tid", "")).lower()
        if not re.fullmatch(r"[0-9a-f]{16}", tid) or classify_tid(tid) != "dlc":
            raise ValueError("A valid DLC title ID is required")
        with self._metadata_lock:
            raw = self.store.settings.get("ignored_dlc", [])
            values = {str(value).lower() for value in raw if isinstance(value, str) and classify_tid(value) == "dlc"} if isinstance(raw, list) else set()
            if body["ignored"]:
                values.add(tid)
            else:
                values.discard(tid)
            if len(values) > 1024:
                raise ValueError("At most 1024 ignored DLC IDs")
            self.store.settings["ignored_dlc"] = sorted(values)
            self.store.save()
        return {"ok": True}

    # -- built-in NSZ tools (switch_nsz) -----------------------------------

    def _nsz_jobs(self) -> switch_nsz.Jobs:
        with self._lock:
            jobs = getattr(self, "_nsz_job_board", None)
            if jobs is None:
                jobs = self._nsz_job_board = switch_nsz.Jobs(on_done=self._record_nsz)
            return jobs

    def _switch_roots(self) -> dict[str, Path]:
        """The routed Switch and Switch 2 shelves, as the Switch report reads them."""
        roots = {}
        for slug in ("switch", "switch-2"):
            target = self.library_for(slug)
            cfg = target[0] if target else {}
            roots[slug] = platform_dir(self.library_root(cfg), slug,
                                      layout=self.library_layout(cfg),
                                      platform_folders=self.platform_folders(cfg))
        return roots

    def switch_nsz_status(self) -> dict:
        """What the NSZ tools can do here; never includes a key value."""
        keys = str(self.store.settings.get("switch_keys_path") or "")
        return {"engine": switch_nsz.engine_status(),
                "nsz_tool": bool(switch_nsz.find_nsz_tool(self._env)),
                "keys": switch_nsz.keys_status(keys),
                "jobs": self._nsz_jobs().list()}

    def _nsz_source(self, body: dict) -> Path:
        """The file a convert request names, confined to the folders ROMarr uses."""
        from .path_guard import confined, env_roots
        platform = str(body.get("platform") or "")
        relative = str(body.get("file") or "")
        if platform or relative:
            roots = self._switch_roots()
            if platform not in roots or not relative:
                raise ValueError("Supply platform (switch or switch-2) and file")
            root = roots[platform]
            candidate = root / relative
            try:
                return Path(confined(str(candidate), [str(root)]))
            except ValueError:
                raise PermissionError("that file is outside the Switch library") from None
        text = str(body.get("path") or "").strip()
        if not text:
            raise ValueError("Supply path, or platform and file")
        roots = list(self._host_roots()) + env_roots(self._env, "ROMARR_IMPORT_ROOTS")
        try:
            return Path(confined(text, roots))
        except ValueError:
            raise PermissionError("that path is outside the folders ROMarr is configured to use "
                                  "(libraries, downloads, data, ROMARR_IMPORT_ROOTS)") from None

    def switch_nsz_convert(self, body) -> dict:
        """Queue one NSZ tool job: decompress, verify or compress."""
        if not isinstance(body, dict):
            raise ValueError("Use a JSON object")
        action = str(body.get("action") or "decompress")
        if action not in switch_nsz.ACTIONS:
            raise ValueError("action must be decompress, verify or compress")
        source = self._nsz_source(body)
        if not source.is_file():
            raise ValueError("that file does not exist")
        return self._queue_nsz(source, action)

    def _queue_nsz(self, source: Path, action: str) -> dict:
        suffix = source.suffix.lower()
        keys = str(self.store.settings.get("switch_keys_path") or "")
        if action == "decompress" and suffix == ".xcz":
            def runner(progress):
                return switch_pack.convert(source, "xci", progress=progress)
        elif action == "verify" and suffix in switch_pack.PACKAGE_SUFFIXES:
            def runner(progress):
                return switch_pack.verify(source, progress=progress)
        elif action in ("decompress", "verify") and suffix in switch_nsz.DECOMPRESS_SUFFIX:
            verify_only = action == "verify"

            def runner(progress):
                return switch_nsz.decompress(source, verify_only=verify_only, progress=progress)
        elif suffix in switch_nsz.TOOL_SUFFIX.get(action, {}):
            compression = str(self.store.settings.get("nsz_compression")
                              or switch_compress.DEFAULT_COMPRESSION)
            env = dict(self._env)

            def runner(progress):
                return switch_nsz.run_nsz_tool(source, action, keys_path=keys,
                                               compression=compression, env=env)
        else:
            raise ValueError(f"cannot {action} a {suffix or 'file'}: decompress takes .nsz, .ncz or "
                             ".xcz; verify takes any Switch package; compress takes .nsp or .xci")
        return self._nsz_jobs().submit(source, action, runner)

    def _record_nsz(self, outcome) -> None:
        """Note a finished NSZ job in History and let the Switch report rescan."""
        if outcome.status == "converted":
            self._switch_cache = None
        detail = (f"{outcome.status}: {Path(outcome.output).name}" if outcome.output and not outcome.error
                  else f"{outcome.status}: {outcome.error}")
        if outcome.files:
            detail += f" ({outcome.verified} of {outcome.files} NCAs verified)"
        if getattr(outcome, "note", ""):
            detail += f". {outcome.note}"
        self.store.record(Event(kind="nsz", game=Path(outcome.source).stem, platform="switch",
                                release=Path(outcome.source).name, detail=detail))
        log.info("nsz: %s %s", Path(outcome.source).name, detail)

    # -- Switch package tools (switch_pack) --------------------------------

    def _package_source(self, body: dict, *, folder: bool = False) -> Path:
        """One package a request names; a split NSP folder too when `folder`."""
        source = self._nsz_source(body)
        if not (source.is_file() or (folder and source.is_dir())):
            raise ValueError("that file does not exist")
        return source

    def switch_package_info(self, body) -> dict:
        """What one NSP, NSZ, XCI or XCZ holds and what it can be converted to."""
        if not isinstance(body, dict):
            raise ValueError("Use a JSON object")
        try:
            return switch_pack.inspect(self._package_source(body))
        except switch_nsz.NszError as exc:
            raise ValueError(str(exc)) from None
        except OSError as exc:
            raise ValueError(f"could not read that file ({type(exc).__name__})") from None

    def switch_package_run(self, body) -> dict:
        """Queue one package job: convert, verify, merge, split, join or firmware."""
        if not isinstance(body, dict):
            raise ValueError("Use a JSON object")
        action = str(body.get("action") or "")
        if action not in switch_pack.ACTIONS:
            raise ValueError("action must be one of " + ", ".join(switch_pack.ACTIONS))
        if action == "merge":
            platform = str(body.get("platform") or "")
            files = body.get("files")
            paths = body.get("paths")
            names = files if isinstance(files, list) else paths if isinstance(paths, list) else None
            if not names or len(names) > 64 or not all(isinstance(n, str) for n in names):
                raise ValueError("Supply files (with platform) or paths: two to 64 packages")
            sources = [self._package_source({"platform": platform, "file": n} if files else {"path": n})
                       for n in names]
            stem = str(body.get("name") or "").strip()
            decompress = body.get("decompress") is True
            to = str(body.get("to") or "nsp")
            keys = str(self.store.settings.get("switch_keys_path") or "")

            def runner(progress):
                return switch_pack.merge(sources, stem, to=to, decompress=decompress,
                                         keys_path=keys, progress=progress)
            return self._nsz_jobs().submit(sources[0], "merge", runner)
        source = self._package_source(body, folder=action == "join")
        if action == "convert":
            to = str(body.get("to") or "")
            keys = str(self.store.settings.get("switch_keys_path") or "")

            def runner(progress):
                return switch_pack.convert(source, to, keys_path=keys, progress=progress)
        elif action == "verify":
            def runner(progress):
                return switch_pack.verify(source, progress=progress)
        elif action == "split":
            def runner(progress):
                return switch_pack.split(source, progress=progress)
        elif action == "join":
            def runner(progress):
                return switch_pack.join(source, progress=progress)
        else:
            def runner(progress):
                return switch_pack.extract_firmware(source, progress=progress)
        return self._nsz_jobs().submit(source, action, runner)

    # -- the queue ----------------------------------------------------------

    @property
    def queue(self) -> list[QueueItem]:
        """Activity, which lives in the store so it survives a restart.

        A property rather than a plain list because every caller already says
        `self.queue`, and a second list kept in step with the stored one by
        hand is precisely the drift this removes.
        """
        return self.store.queue

    @queue.setter
    def queue(self, items) -> None:
        self.store.set_queue(items)

    # -- wanted ---------------------------------------------------------------

    @staticmethod
    def _title_key(value) -> str:
        """Compare titles across punctuation and Latin accents, never across scripts.

        Pokémon and Pokemon are one game; ガ and カ are different words, so
        only Latin letters lose their combining marks.
        """
        folded = []
        for char in unicodedata.normalize("NFKC", str(value or "")).casefold():
            if char.isascii() or not unicodedata.name(char, "").startswith("LATIN"):
                folded.append(char)
            else:
                folded.append(unicodedata.normalize("NFKD", char)[0])
        return "".join(c for c in folded if c.isalnum())

    @staticmethod
    def _is_local(game) -> bool:
        """Rows from a cloud catalogue are browsable, not owned."""
        return str(getattr(game, "origin", "local") or "local").casefold() == "local"

    @staticmethod
    def _slug_of(game) -> str:
        slug = str(getattr(game, "platform_slug", "") or "")
        if slug:
            return slug
        raw = str(getattr(game, "platform", "") or "").strip()
        if not raw:
            return ""
        plat = resolve(raw)
        return plat.slug if plat is not None else raw

    def _owned_keys(self) -> set:
        library, _, _ = self._library_cache
        return {(self._title_key(g.name), self._slug_of(g).casefold())
                for g in (library or []) if self._is_local(g)}

    def _igdb_platform_ids(self, cfg: dict, slug: str, *, strict: bool = False) -> list[int]:
        """IGDB platform ids whose names resolve to this ROMarr platform.

        With `strict`, a failure to read IGDB's platform list raises instead
        of reading as "IGDB does not list this platform".
        """
        cache = getattr(self, "_igdb_platform_cache", None)
        config_key = (str(cfg.get("id") or ""), str(cfg.get("client_id") or ""), str(cfg.get("token") or ""))
        if cache is None or time.time() - cache[0] > 6 * 3600 or cache[2] != config_key:
            try:
                cache = (time.time(), igdb_catalog_platforms(cfg), config_key)
            except Exception:  # noqa: BLE001 - search still works unfiltered
                if strict:
                    raise
                return []
            self._igdb_platform_cache = cache
        ids = []
        for row in cache[1]:
            plat = resolve(row.get("name", ""))
            if plat is not None and plat.slug == slug:
                ids.append(int(row["id"]))
        return ids

    def _rawg_platform_ids(self, cfg: dict, slug: str, *, strict: bool = False) -> list[int]:
        """RAWG platform ids whose names resolve to this ROMarr platform.

        With `strict`, a failure to read RAWG's platform list raises.
        """
        cache = getattr(self, "_rawg_platform_cache", None)
        config_key = (str(cfg.get("id") or ""), str(cfg.get("api_key") or ""))
        if cache is None or time.time() - cache[0] > 6 * 3600 or cache[2] != config_key:
            try:
                cache = (time.time(), rawg_platforms(cfg), config_key)
            except Exception:  # noqa: BLE001 - another provider may answer
                if strict:
                    raise
                return []
            self._rawg_platform_cache = cache
        return [int(row["id"]) for row in cache[1]
                if (plat := resolve(row.get("name", ""))) is not None
                and plat.slug == slug]

    def _lancache_jobs(self) -> list[tuple[str, str]]:
        s = self.store.settings
        return [(prov, s.get(lancache.PROVIDER_KEYS[prov]))
                for prov in lancache.PROVIDERS if s.get(lancache.PROVIDER_KEYS[prov])]

    def _scheduled_lancache_prefill(self) -> str:
        """Run every configured LanCache prefill program, one after another."""
        try:
            out = self.start_lancache_prefill(provider="all")
        except RuntimeError:
            return "LanCache prefill already running"
        except ValueError as err:
            return f"LanCache prefill skipped: {err}"
        return "Started LanCache prefill (" + ", ".join(out.get("providers", [])) + ")"

    def lancache_check(self) -> dict:
        """Whether Steam on this network would use the LanCache (a DNS check)."""
        return lancache.check_dns(self.store.settings.get(lancache.ADDRESS_KEY, ""))

    def lancache_prefill_status(self) -> dict:
        s = self.store.settings
        st = self.lancache_prefill.status()
        providers = {
            prov: bool(s.get(key))
            for prov, key in lancache.PROVIDER_KEYS.items()
        }
        library, _, _ = self._library_cache
        owned_pc = [
            g.name for g in (library or [])
            if self._is_local(g)
            and self._slug_of(g).casefold() in ("win", "pc", "windows", "linux")
        ]
        completed_lines = st.get("completed_lines") or st.get("output") or []
        reconcile = lancache.reconcile_cached_games(owned_pc, completed_lines)
        return {"configured": any(providers.values()),
                "providers": providers,
                "interval_hours": int(s.get(lancache.SCHEDULE_KEY, 0) or 0),
                "mode": s.get(lancache.MODE_KEY, "selected"),
                "os": s.get(lancache.OS_KEY, "windows"),
                "address": s.get(lancache.ADDRESS_KEY, ""),
                "reconcile": reconcile,
                **st}

    def start_lancache_prefill(self, *, dry_run: bool = False, provider: str = "steam") -> dict:
        """Run SteamPrefill, EpicPrefill or BattleNetPrefill in the background,
        or with provider "all", every configured one in turn."""
        s = self.store.settings
        mode = s.get(lancache.MODE_KEY, "selected")
        system = s.get(lancache.OS_KEY, "windows")
        if str(provider or "").strip().lower() == "all":
            return self.lancache_prefill.start_many(self._lancache_jobs(), mode, system,
                                                    dry_run=dry_run)
        prov = lancache.parse_provider(provider)
        key = lancache.PROVIDER_KEYS[prov]
        return self.lancache_prefill.start(s.get(key, ""), mode, system,
                                           dry_run=dry_run, provider=prov)

    def trending_mods(self, title: str) -> dict:
        """Nexus Mods' trending mods for a game page, cached; never raises."""
        return self.trending_mods_cache.get(
            self.store.settings.get(nexus_mods.SETTING_KEY, ""), title)

    def time_to_beat(self, title: str) -> dict:
        """IGDB's time-to-beat for a game page, cached; never raises."""
        cfg = igdb_catalog_config(self.store.list_items("metadata_providers"))
        return self.time_to_beat_cache.get(cfg, title)

    def discover_scene(self, *, limit: int = 60, refresh: bool = False) -> dict:
        """Latest scene game and console releases from xREL.to.

        Each row carries `state` (library, downloading, monitored,
        unmonitored or empty) when the release names a platform ROMarr files.
        """
        out = self.scene_feed.latest(limit=limit, refresh=refresh)
        known = self._owned_keys()
        items = []
        for row in out["items"]:
            row = dict(row)
            row["state"] = (self._game_state(row["title"], row["platform"], known)
                            if row["platform"] else "")
            row["owned"] = row["state"] == "library"
            items.append(row)
        return {**out, "items": items}

    def discover_platform(self, platform_name: str, *, sort: str = "popular",
                          query: str = "", page: int = 1, limit: int = 40,
                          provider: str = "") -> dict:
        """One page of one platform's catalogue, marked with where each game stands.

        Unlike the storefront shelves, every row here is about one platform
        ROMarr files, so each can say whether it is already in the library,
        downloading or wanted, and be added without picking a platform.
        """
        platform = resolve(platform_name)
        if platform is None:
            return {"platform": None, "items": [], "has_more": False,
                    "provider": None, "provider_label": "",
                    "error": f"unknown platform: {platform_name!r}"}

        def ids_for(cfg: dict) -> list[int]:
            kind = str(cfg.get("type") or "").lower()
            if kind == "igdb":
                return self._igdb_platform_ids(cfg, platform.slug, strict=True)
            if kind == "rawg":
                return self._rawg_platform_ids(cfg, platform.slug, strict=True)
            return []

        result = metadata_browse_platform(
            self.store.list_items("metadata_providers"), ids_for,
            sort=sort, query=query, page=page, limit=limit, provider=provider)
        known = self._owned_keys()
        for row in result["items"]:
            row["state"] = self._game_state(row.get("title", ""), platform.slug, known)
            row["owned"] = row["state"] == "library"
        result.update({"platform": {"slug": platform.slug, "name": platform.name},
                       "sort": sort, "query": str(query or "").strip()[:200],
                       "page": max(1, int(page or 1))})
        return result

    def _owned_platforms_by_title(self) -> dict[str, set[str]]:
        """Title key -> every platform slug the local library holds it on."""
        out: dict[str, set[str]] = {}
        for key, slug in self._owned_keys():
            out.setdefault(key, set()).add(slug)
        return out

    def other_platforms(self, title: str, slug: str) -> list[dict]:
        """Where else this game stands: owned, downloading or wanted elsewhere.

        Gamarr's "add another platform of an owned game": the game page lists
        each other platform the title is on, so adding the Switch copy of a
        game you own on PS4 is one click instead of a new search.
        """
        key = self._title_key(title)
        if not key:
            return []
        here = str(slug or "").casefold()
        known = self._owned_keys()
        slugs = {s for k, s in known if k == key}
        slugs |= {q.platform.casefold() for q in self.store.queue
                  if self._title_key(q.game) == key}
        slugs |= {w.platform.casefold() for w in self.store.wanted
                  if self._title_key(w.game) == key}
        out = []
        for other in sorted(slugs - {here, ""}):
            state = self._game_state(title, other, known)
            if not state:
                continue
            platform = resolve(other)
            out.append({"platform": other,
                        "platform_name": platform.name if platform else other,
                        "state": state})
        return out

    def _game_state(self, title: str, slug: str, known: set | None = None) -> str:
        """library | downloading | monitored | unmonitored | '' for one game."""
        key = self._title_key(title)
        if known is None:
            known = self._owned_keys()
        if (key, slug.casefold()) in known:
            return "library"
        for q in self.store.queue:
            if (q.platform == slug and self._title_key(q.game) == key
                    and q.state in ("grabbed", "downloading", "queued")):
                return "downloading"
        for w in self.store.wanted:
            if w.platform == slug and self._title_key(w.game) == key:
                return "monitored" if w.monitored else "unmonitored"
        return ""

    def lookup(self, query: str, platform_name: str = "") -> dict:
        """Search IGDB for games to add, with where each one stands here."""
        cfg = igdb_catalog_config(self.store.list_items("metadata_providers"))
        if cfg is None:
            return {"configured": False, "items": []}
        platform = resolve(platform_name) if platform_name else None
        if platform_name and platform is None:
            return {"configured": True, "items": [], "error": "Unknown platform"}
        ids = self._igdb_platform_ids(cfg, platform.slug) if platform else []
        try:
            rows, _ = igdb_catalog_search(cfg, query, 24, 0, ids or None)
        except Exception as err:  # noqa: BLE001
            log.warning("IGDB lookup failed: %s", err.__class__.__name__)
            return {"configured": True, "items": [], "error": "IGDB did not answer"}
        known = self._owned_keys()
        items = []
        for row in rows:
            options, seen = [], set()
            for opt in row.get("platformOptions") or []:
                plat = resolve(opt.get("name", ""))
                if plat is None or plat.slug in seen:
                    continue
                if platform is not None and plat.slug != platform.slug:
                    continue
                seen.add(plat.slug)
                options.append({"slug": plat.slug, "name": plat.name,
                                "state": self._game_state(row["title"], plat.slug, known)})
            if not options:
                continue
            year = (row.get("releaseDate") or "")[:4]
            items.append({"igdb_id": row.get("igdbId"), "title": row["title"],
                          "year": int(year) if year.isdigit() else None,
                          "cover": row.get("coverUrl") or "",
                          "summary": row.get("summary") or "",
                          "genres": row.get("genres") or [],
                          "options": options})
        return {"configured": True, "items": items}

    def add_wanted(self, game: str, platform_name: str, *, monitored: bool = True,
                   search: bool = False, parts=None) -> dict:
        """Add a game the way Radarr's Add dialog does: monitor it, maybe search now.

        `parts` asks a request for the update and DLC as well as (or
        instead of) the game; a request for extras alone may own the game.
        """
        platform = resolve(platform_name)
        if platform is None:
            return {"ok": False, "error": f"unknown platform: {platform_name!r}"}
        try:
            asked = self._request_parts(game, platform, parts)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        state = self._game_state(game, platform.slug)
        if state == "library" and (asked is None or BASE in asked):
            return {"ok": False, "error": "already in the library", "state": state}
        self.store.want(game, platform.slug, monitored=monitored,
                        parts=asked if parts is not None else None)
        self.store.set_monitored(game, platform.slug, monitored)
        self.store.record(Event(kind="wanted", game=game, platform=platform.slug,
                                detail="added to Wanted" + ("" if monitored else " (unmonitored)")))
        result = {"ok": True, "state": "monitored" if monitored else "unmonitored"}
        if search:
            result["search"] = self.request(game, platform.slug)
        return result

    def game_detail(self, platform_slug: str, game_id: str = "", title: str = "",
                    source: str = "", library_id: str = "") -> dict:
        """Everything the game page shows, assembled from what ROMarr already has.

        Game ids are local to their library. Title links compare the matching
        versions, and source-qualified links stay within the specified library.
        """
        from .game_versions import compare

        platform = resolve(platform_slug)
        slug = platform.slug if platform else platform_slug
        library, _, _ = self._library_cache
        on_platform = [g for g in (library or [])
                       if self._slug_of(g).casefold() == slug.casefold()]
        title_key = self._title_key(title)
        matches = [g for g in on_platform
                   if (g.library_id == library_id if library_id
                       else not source or g.source == source)
                   and (str(g.id) == game_id if game_id
                        else title_key and self._title_key(g.name) == title_key)]
        regions = (self.store.settings.get("preferred_regions")
                   or ("usa", "world", "europe", "japan"))
        row = matches[0] if matches else None
        lookup_title = (row.name if row is not None else title) or ""
        # Every row this link matched (an id two libraries share can name two
        # different games), plus same-title rows from any library.
        keys = {self._title_key(g.name) for g in matches} or ({title_key} if title_key else set())
        matched = {id(g) for g in matches}
        siblings = [g for g in on_platform
                    if id(g) in matched or self._title_key(g.name) in keys]
        comparison = compare(siblings, regions) if len(siblings) > 1 or (row is None and siblings) else {}
        chosen = (self.store.game_meta(slug, lookup_title).get("preferred_version")
                  if lookup_title else None) or {}
        if not isinstance(chosen, dict):
            chosen = {}

        def version_key(game_id, source, library_id):
            return str(game_id), library_id, "" if library_id else source

        versions = comparison.get("versions", [])
        preferred = [v for v in versions if v["id"] == chosen.get("id")
                     and (v["library_id"] == chosen["library_id"] if chosen.get("library_id")
                          else v["source"] == chosen.get("source"))]
        # A reference saved by an older version only has a display name.
        # If several libraries now share it, don't apply that default.
        preferred_row = preferred[0] if len(preferred) == 1 else None
        if len(matches) > 1:
            allowed = {version_key(g.id, g.source, g.library_id): g for g in matches}
            ranked = [v for v in versions
                      if version_key(v["id"], v["source"], v["library_id"]) in allowed]
            pick = preferred_row if preferred_row in ranked else (ranked[0] if ranked else None)
            if pick:
                row = allowed[version_key(pick["id"], pick["source"], pick["library_id"])]

        current = version_key(row.id, row.source, row.library_id) if row is not None else None
        for v in versions:
            v["library_name"] = self._library_label(v["source"], v["library_id"])
            v["current"] = version_key(v["id"], v["source"], v["library_id"]) == current
            v["preferred"] = v is preferred_row
            v.update(self._romm_version_actions(slug, v))
        name = (row.name if row is not None else title) or ""
        key = self._title_key(name)
        wanted = next((asdict(w) for w in self.store.wanted
                       if w.platform == slug and self._title_key(w.game) == key), None)
        queue = [asdict(q) for q in self.store.queue
                 if q.platform == slug and self._title_key(q.game) == key]
        history = [e for e in self.store.history(500)
                   if e.get("platform") == slug and self._title_key(e.get("game")) == key][:25]
        recovery = (None if row is not None else
                    self._game_recovery(on_platform, title_key, game_id, source, library_id))
        link_notice = ""
        if len(matches) > 1 and game_id and not library_id:
            link_notice = (f"This older link names record {game_id} without saying which library, and "
                           f"{len(matches)} libraries have it. ROMarr opened the best-ranked one; "
                           "the versions below tell them apart.")
        row_source = row.source if row is not None else source
        row_library_id = row.library_id if row is not None else library_id
        rom_id = str(row.id) if row is not None else ""
        romm = self._romm_link_base(row_source, row_library_id) if rom_id else ""
        return {"platform": slug, "platform_name": platform.name if platform else slug,
                "title": name, "source": row_source if row is not None else "",
                "library_id": row_library_id if row is not None else "",
                "result": "found" if row is not None else RECOVERY_RESULT[recovery["kind"]],
                "recovery": recovery,
                "link_notice": link_notice,
                "in_library": row is not None and self._is_local(row),
                "item": asdict(row) if row is not None else None,
                "rom_id": rom_id, "wanted": wanted, "queue": queue, "history": history,
                "meta": (self.store.game_meta(str(getattr(row, "platform", "") or slug), name)
                         if name else {}),
                "romm_url": f"{romm}/rom/{quote(rom_id, safe='')}" if romm and rom_id else "",
                "versions": versions,
                "other_platforms": self.other_platforms(name, slug) if name else [],
                "recommended_reason": comparison.get("reason", ""),
                "ambiguous": len(matches) > 1,
                "preferred_version": chosen,
                # The key the default is saved and read under, whichever
                # row is showing.
                "preference_title": lookup_title}

    def _library_key(self, cfg: dict, backend: object) -> str:
        """The key a library failure is recorded under: its ID, else its name."""
        return str(cfg.get("id") or cfg.get("name") or getattr(backend, "name", ""))

    def _offline_libraries(self) -> list[dict]:
        """Configured libraries whose last read failed, with the reason."""
        return [{"id": str(cfg.get("id") or ""),
                 "name": str(cfg.get("name") or getattr(backend, "name", "library")),
                 "detail": self._library_reasons[self._library_key(cfg, backend)]}
                for cfg, backend in self.game_libraries
                if self._library_key(cfg, backend) in self._library_reasons]

    def _library_label(self, source: str, library_id: str) -> str:
        """The library's current display name, else the label the row carries."""
        entry = self._library_source(source, library_id)
        return (entry[0].get("name") or entry[1].name) if entry else source

    def _game_recovery(self, on_platform: list, title_key: str, game_id: str,
                       source: str, library_id: str) -> dict:
        """Say why a link opened nothing and list what could be meant instead.

        The candidates are only offered: nothing here picks one, because a
        record ID from a library that is gone or unreadable can name a
        different game in the library that does answer.
        """
        offline = self._offline_libraries()
        detail = {"kind": "missing", "message": "", "library": None, "offline": offline,
                  "basis": "title" if title_key else "record-id", "candidates": []}
        label = source or "that library"
        configured = [(cfg, backend) for cfg, backend in self.game_libraries
                      if (str(cfg.get("id") or "") == library_id if library_id
                          else bool(source)
                          and (cfg.get("name") or getattr(backend, "name", "library")) == source)]
        if library_id and not configured:
            detail.update(kind="library-removed", message=(
                f"The library this link points to ({label}) is no longer configured. "
                "It was removed or disabled, so ROMarr cannot say which game this was."))
        elif source and not configured:
            detail.update(kind="library-not-found", message=(
                f"No library is named {source}. It was renamed or removed, and this older "
                "link only carries the name, so ROMarr cannot tell which."))
        else:
            ids = {str(cfg.get("id") or "") for cfg, _ in configured}
            names = {str(cfg.get("name") or "") for cfg, _ in configured}
            down = [o for o in offline if o["id"] in ids or (not o["id"] and o["name"] in names)]
            if down:
                detail.update(kind="library-offline", library={"id": down[0]["id"], "name": down[0]["name"]},
                              message=(f"{down[0]['name']} could not be read just now, so this "
                                       f"version is unavailable rather than gone. {down[0]['detail']}"))
            elif self._library_scan.get("running") or (
                    self._library_cache[0] is None and not offline):
                detail.update(kind="reading", message=(
                    "ROMarr is still reading your libraries, so it cannot tell yet whether "
                    "this version exists. Try again in a moment."))
                return detail
            elif configured:
                cfg = configured[0][0]
                detail.update(library={"id": str(cfg.get("id") or ""), "name": str(cfg.get("name") or "")},
                              message=f"{label} is readable, but it no longer lists this version.")
            elif offline:
                detail["message"] = ("No readable library lists this game. "
                                     f"{len(offline)} could not be read, so it may be in one of those.")
            else:
                detail["message"] = "No library lists this game on this platform."
        if title_key:
            rows = [g for g in on_platform if self._title_key(g.name) == title_key]
        elif game_id:
            rows = [g for g in on_platform if str(g.id) == game_id]
        else:
            rows = []
        detail["candidates"] = [
            {"id": str(g.id), "name": g.name, "file_name": g.file_name, "source": g.source,
             "library_id": g.library_id, "library_name": self._library_label(g.source, g.library_id)}
            for g in rows[:12]]
        return detail

    def _library_source(self, source: str, library_id: str = "") -> tuple[dict, object] | None:
        """Resolve a library ID or an unambiguous legacy source label."""
        matches = [(cfg, backend) for cfg, backend in self.game_libraries
                   if (str(cfg.get("id") or "") == library_id if library_id
                       else not source or (cfg.get("name") or getattr(backend, "name", "library")) == source)]
        return matches[0] if len(matches) == 1 else None

    def _romm_link_base(self, source: str, library_id: str = "") -> str:
        """The browser address for the selected RomM, without credentials."""
        settings = self.store.settings
        entry = self._library_source(source, library_id)
        url = ""
        if entry is not None and isinstance(entry[1], Romm):
            cfg, _ = entry
            own = str(cfg.get("public_url") or "")
            url = own or str(cfg.get("url") or "")
            if not own and len(self.game_libraries) == 1:
                url = str(settings.get("romm_public_url") or url)
        elif not self.game_libraries and not (source or library_id):
            url = str(settings.get("romm_public_url") or settings.get("_romm_url") or "")
        try:
            parts = urlsplit(url)
        except ValueError:
            return ""
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1],
                           parts.path.rstrip("/"), "", ""))

    def _romm_version_actions(self, slug: str, version: dict) -> dict:
        """Use the chosen RomM's own session and existing play and download paths."""
        from .game_versions import SAVE_EXTENSIONS
        from .playability import EMULATORJS, LOCAL, RUFFLE

        base = self._romm_link_base(version["source"], version["library_id"])
        rom_id = version["id"]
        actions = {"romm_url": "", "play_url": "", "download_url": ""}
        if not base or not re.fullmatch(r"[0-9]+", rom_id):
            return actions
        actions["romm_url"] = f"{base}/rom/{rom_id}"
        if not version["local"] or version["content"] in SAVE_EXTENSIONS:
            return actions
        name = version["file_name"]
        if version["file_name_known"] and name and name not in (".", "..") and not any(ch in "/\\" or ord(ch) < 32 for ch in name):
            actions["download_url"] = f"{base}/api/roms/{rom_id}/content/{quote(name, safe='')}"
        playback = routes_for_file(version["content"] or version["extension"], slug, players=self.players)
        paths = {EMULATORJS: "ejs", RUFFLE: "ruffle"}
        for route in playback.routes:
            if route.kind == LOCAL and route.player in paths:
                actions["play_url"] = f"{actions['romm_url']}/{paths[route.player]}"
                break
        return actions

    def drop_request(self, game: str, platform_name: str) -> bool:
        """Take something off Wanted without pretending it arrived.

        `fulfil` is what an import calls, and it means the game is in the
        library now. This is the other reason a request leaves the list -- it
        was a typo, or you changed your mind -- and somebody reading History
        later has to be able to tell those apart.

        The platform is resolved so the API is as forgiving as every other
        one here ("Super Nintendo" and "snes" are the same request), falling
        back to the raw string so an entry stored under a slug this build no
        longer recognises can still be removed.
        """
        platform = resolve(platform_name) if platform_name else None
        slug = (platform.slug if platform is not None
                else str(platform_name or "").strip())
        removed = self.store.unwant(game, slug)
        if not removed and not slug:
            # Fallback if an entry was stored under whitespace or None
            removed = self.store.unwant(game, "")
        if removed:
            self.store.record(Event(kind="ignored", game=game, platform=slug,
                                    detail="request dropped"))
        return removed

    def reload_policy(self) -> None:
        """Rebuild the operator's selection policy and notification fan-out.

        Held on the service rather than rebuilt per search: a blocklist is
        read on every candidate, and re-parsing it thousands of times during
        one interactive search is work nobody asked for.
        """
        self.profile = ReleaseProfile.from_settings(self.store.settings)
        self.blocklist = Blocklist.from_items(
            self.store.list_items("blocklist"))
        self.notifier = Notifier(
            self.store.list_items("connections"),
            base_url=(os.environ.get("ROMARR_PUBLIC_URL")
                      or str(self.store.settings.get("public_url") or "")))

    def profile_for(self, platform: Any = None) -> ReleaseProfile:
        """Resolve the release profile for a given platform, with fallback to global."""
        if not platform:
            return self.profile
        return ReleaseProfile.from_settings(self.store.settings, platform=platform)

    def block(self, release, reason: str = "") -> dict:
        """Never take this release again, and record why."""
        entry = self.blocklist.add(release, reason=reason)
        self.store.put_item("blocklist", entry)
        return entry

    def block_id(self, entry_id: str, *, title: str = "", indexer: str = "",
                 size: int = 0, reason: str = "", game: str = "",
                 platform: str = "", download_client: str = "",
                 download_id: str = "", manual: bool = False) -> dict:
        """Block one release identity, for callers holding a queue row."""
        entry = self.blocklist.add_entry(
            entry_id, title=title, indexer=indexer, size=size, reason=reason,
            game=game, platform=platform, download_client=download_client,
            download_id=download_id, manual=manual,
        )
        self.store.put_item("blocklist", entry)
        return entry

    #: How many replacement grabs one sweep may make. A dead release is
    #: retired the moment it is noticed, but every replacement costs a full
    #: indexer search, and twenty of them at once is how a tracker decides
    #: ROMarr is a scraper.
    MAX_REGRABS_PER_SWEEP = 3

    def retire_dead_downloads(self) -> dict:
        with self._collection_lock:
            self.clear_old_imported()
            return self._retire_dead_downloads()

    def clear_old_imported(self, now: datetime | None = None) -> int:
        """Drop imported rows older than the configured hours (#548).

        Off at 0. An imported row is finished work: History keeps the
        record, and a queue holding thousands of them is slow to load.
        """
        try:
            hours = int(self.store.settings.get("auto_clear_imported_queue_hours") or 0)
        except (TypeError, ValueError):
            return 0
        if hours <= 0:
            return 0
        now = now or datetime.now(timezone.utc)
        cutoff = now.timestamp() - hours * 3600

        def old(row) -> bool:
            stamp = getattr(row, "imported_at", "") or row.at
            try:
                when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            except ValueError:
                return False
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return when.timestamp() <= cutoff

        with self._lock:
            before = len(self.queue)
            self.queue[:] = [q for q in self.queue if not (q.state == "imported" and old(q))]
            removed = before - len(self.queue)
        return removed

    def _retire_dead_downloads(self) -> dict:
        """Blocklist downloads that died, then grab the next best release.

        The Blocklist has existed since 0.7 and nothing ever added to it on
        its own, which made a failed download a loop: `best_release` is
        deterministic, so removing the dead torrent by hand and letting the
        next sweep run scored the same results the same way and grabbed the
        same dead file again. Retiring the release is the half that makes the
        retry land somewhere new.

        Four things count as dead, and one thing deliberately does not:
        a client that refused the release, a download the client reports it
        gave up on for a reason that blames the release, a download that
        finished with no ROMs in it, and one that has sat unfinished past the
        stall timeout. A failure that is the *install's* fault -- no download
        client configured for the protocol -- is not the release's doing and
        is left alone, or the operator would come back to a blocklist full of
        perfectly good torrents.
        """
        if not self.store.settings.get("blocklist_failed_downloads", True):
            return {"blocklisted": 0, "regrabbed": 0,
                    "message": "failed download handling is off"}

        try:
            stall_minutes = int(self.store.settings.get("stalled_timeout_minutes") or 0)
        except (TypeError, ValueError):
            stall_minutes = 0

        # Keyed by the reporting client and its job id, never by title: the
        # same release name often comes from several indexers, and an old
        # failure must not be pinned on a new grab that happens to share it.
        failures = {(job["client_id"], job["id"]): job
                    for job in self._failed_jobs() if job.get("id")}
        now = datetime.now(timezone.utc)
        dead: list[QueueItem] = []
        with self._lock:
            rows = list(self.queue)
        for row in rows:
            probe_identity = None
            with self._lock:
                if (not any(current is row for current in self.queue)
                        or row.blocklisted or not row.release_id):
                    continue
                failure = (failures.get((row.download_client, row.download_id))
                           if row.download_client and row.download_id else None)
                if (row.state == "grabbed" and failure is not None
                        and failure.get("release_fault")):
                    row.state = "failed"
                    row.release_fault = True
                    if failure.get("scope"):
                        row.failure_scope = str(failure["scope"])
                    row.detail = (f"{failure['client']} failed the download: "
                                  f"{failure['detail']}")
                if row.state in ("failed", "import-failed") and row.release_fault:
                    dead.append(row)
                    continue
                if row.state == "grabbed" and stall_minutes > 0:
                    age = self._row_age_minutes(row, now)
                    if age is not None and age >= stall_minutes:
                        probe_identity = (row.release_id, row.download_client,
                                          row.download_id, row.at)

            if probe_identity is None:
                continue
            # Do not hold the queue lock during network calls. Retire only on
            # affirmative confirmation of inactivity (False). Both True (alive
            # or complete) and None (client unreachable / API error) protect the
            # download from false stall retirement and blocklisting (#381).
            if "_is_download_active_or_complete" in self.__dict__:
                if self._is_download_active_or_complete(row):
                    continue
            elif self._download_liveness(row) is not False:
                continue
            with self._lock:
                if (not any(current is row for current in self.queue)
                        or row.blocklisted or row.state != "grabbed"):
                    continue
                if (row.release_id, row.download_client,
                        row.download_id, row.at) != probe_identity:
                    continue
                age = self._row_age_minutes(row, now)
                if age is None or age < stall_minutes:
                    continue
                row.state = "failed"
                row.release_fault = True
                row.detail = f"stalled: no import after {int(age)} minutes"
                dead.append(row)

        blocklisted = 0
        regrabbed = 0
        retried: set[tuple[str, str]] = set()
        for row in dead:
            self._remove_dead_from_client(row)
            reason = row.detail or f"download {row.state}"
            # A failure scoped to one file of a collection torrent blocks
            # only that file; the rest of the collection stays usable.
            scope = scoped_path(getattr(row, "failure_scope", ""))
            block_as = f"{row.release_id}#{scope}" if scope else row.release_id
            self.block_id(block_as, title=row.release,
                          indexer=row.indexer, size=row.size,
                          reason=reason, game=row.game, platform=row.platform,
                          download_client=row.download_client,
                          download_id=row.download_id,
                          manual=bool(getattr(row, "manual", False)))
            row.blocklisted = True
            blocklisted += 1
            self.store.record(Event(kind="ignored", game=row.game,
                                    platform=row.platform, release=row.release,
                                    indexer=row.indexer,
                                    detail=f"blocklisted -- {reason}"))
            if self.store.settings.get("auto_clear_failed_queue", True):
                with self.store._lock:
                    self.queue[:] = [q for q in self.queue if q is not row]
            # For a row grabbed by hand (manual=True), do not replace it automatically
            # and do not put the search text on Wanted (#119).
            if getattr(row, "manual", False):
                continue
            key = (row.game.lower(), row.platform)
            if key in retried or regrabbed >= self.MAX_REGRABS_PER_SWEEP:
                continue
            retried.add(key)
            # Back on the Wanted list first: the replacement search can fail
            # too, and a request that has lost its dead download and never
            # reached Wanted is one nothing will ever look for again.
            self.store.want(row.game, row.platform)
            try:
                if self._automatic_request(
                        row.game, row.platform,
                        external_request_id=row.external_request_id).get("ok"):
                    regrabbed += 1
            except Exception as err:      # one bad row must not stop the rest
                log.warning("replacement grab for %r failed: %s", row.game, err)
        self.store.save()
        message = (f"retired {blocklisted} dead download(s), "
                   f"grabbed {regrabbed} replacement(s)")
        return {"blocklisted": blocklisted, "regrabbed": regrabbed,
                "message": message}

    def _failed_jobs(self) -> list[dict]:
        """Jobs a download client reports it gave up on, tagged with its name.

        Only clients with `failed_jobs` answer. For every other client this is
        empty, and the stall timeout stays the only way a dead download is
        noticed, as it always was.
        """
        jobs = []
        for client in self.clients:
            report = getattr(client, "failed_jobs", None)
            if report is None or not getattr(client, "configured", True):
                continue
            name = getattr(client, "name", "the download client")
            client_id = getattr(client, "romarr_id", "")
            try:
                jobs.extend({**job, "client": name, "client_id": client_id}
                            for job in report())
            except Exception as err:
                # One unreachable client must not stop the sweep.
                log.warning("%s failed_jobs() failed: %s", name, err)
        return jobs

    #: qBittorrent states for a torrent that is waiting its turn or was paused
    #: by the operator -- not stalled, whatever its age (see below).
    _WAITING_TORRENT_STATES = frozenset({"queuedDL", "pausedDL", "stoppedDL"})

    def _is_download_active_or_complete(self, row: QueueItem) -> bool:
        """Return True if a download client reports `row` is completed or actively transferring (#108)."""
        return self._download_liveness(row) is True

    def _download_liveness(self, row: QueueItem) -> bool | None:
        """True if a client says `row` is alive, False if clients answered and it is not,
        None if a client could not be asked (so nothing can be said either way)."""
        errored = False
        for client in self.clients:
            if not getattr(client, "configured", True):
                continue
            client_id = str(getattr(client, "romarr_id", "") or getattr(client, "config_id", "") or "")
            client_protocol = str(getattr(client, "protocol", "") or "")
            try:
                completed = getattr(client, "completed", None)
                if callable(completed):
                    # Look, don't fetch: the site, hub and debrid lanes download
                    # inside completed(), and a stall check must not start (or
                    # fail) the very download it is judging.
                    try:
                        finished = completed(fetch=False)
                    except TypeError:
                        finished = completed()
                    for item in finished:
                        if match_queue_item([row], item, client_id=client_id, client_protocol=client_protocol) is not None:
                            return True
                    if getattr(client, "_last_api_error", False):
                        errored = True
            except Exception:
                errored = True
            try:
                active_fn = (getattr(client, "active_downloads", None)
                             or getattr(client, "torrents", None))
                if callable(active_fn):
                    for item in active_fn():
                        if match_queue_item([row], item, client_id=client_id, client_protocol=client_protocol) is None:
                            continue
                        progress = float(item.get("progress", 0) or 0)
                        if progress >= 1.0 or item.get("worker_active") is True:
                            return True
                        dlspeed = int(item.get("dlspeed", 0) or 0)
                        state = str(item.get("state") or "")
                        # Waiting, not dead. With queueing on, qBittorrent
                        # holds every torrent past `max_active_downloads` (4
                        # by default) in queuedDL, and one the operator
                        # paused sits in pausedDL/stoppedDL. Neither has had
                        # a chance to download, so the grab's age says
                        # nothing about the release: retiring them after the
                        # stall timeout blocklisted and deleted 2,240 queued
                        # torrents on one install.
                        if state in self._WAITING_TORRENT_STATES:
                            row.waited_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                            return True
                        if dlspeed > 0 or state in (
                            "downloading", "forcedDL", "checkingDL",
                            "checkingUP", "allocating", "moving",
                            "uploading", "stalledUP", "queuedUP", "forcedUP",
                        ):
                            if state == "downloading" and dlspeed == 0 and int(item.get("num_seeds", 0) or 0) == 0:
                                continue
                            return True
            except Exception:
                errored = True
        return None if errored else False

    def _remove_dead_from_client(self, row: QueueItem) -> bool:
        """Best-effort removal of a retired/stalled download from its client (#108)."""
        removed = False
        for client in self.clients:
            if not getattr(client, "configured", True):
                continue
            client_id = getattr(client, "romarr_id", "") or getattr(client, "config_id", "")
            if row.download_client and client_id and str(row.download_client) != str(client_id):
                continue
            remover = getattr(client, "remove_download", None)
            if callable(remover) and row.download_id:
                try:
                    if remover(row.download_id):
                        removed = True
                        continue
                except Exception as err:
                    log.warning("could not remove dead download %r from %s: %s",
                                row.download_id, getattr(client, "name", client), err)
            client_protocol = str(getattr(client, "protocol", "") or "")
            deleter = getattr(client, "delete_torrent", None)
            torrents_fn = getattr(client, "torrents", None)
            if callable(deleter) and callable(torrents_fn):
                try:
                    for item in torrents_fn():
                        if match_queue_item([row], item, client_id=str(client_id), client_protocol=client_protocol) is not None:
                            thash = str(item.get("hash") or "").strip()
                            if thash and deleter(thash):
                                removed = True
                except Exception:
                    pass
        return removed

    @staticmethod
    def _row_age_minutes(row, now) -> float | None:
        """How long this row has been eligible to download, or None if it will not say.

        Measured from the grab, or from the last time a client reported the
        download waiting in its queue or paused, whichever is later: a
        torrent that waited out the whole stall timeout behind qBittorrent's
        active-download limit must not be retired the moment it starts.
        """
        try:
            stamped = datetime.fromisoformat(row.at)
        except (TypeError, ValueError):
            return None
        if stamped.tzinfo is None:
            stamped = stamped.replace(tzinfo=timezone.utc)
        waited = getattr(row, "waited_at", "") or ""
        if waited:
            try:
                left = datetime.fromisoformat(waited)
            except (TypeError, ValueError):
                left = None
            if left is not None:
                if left.tzinfo is None:
                    left = left.replace(tzinfo=timezone.utc)
                stamped = max(stamped, left)
        return (now - stamped).total_seconds() / 60.0

    def _find_client_download_for_block(self, entry: dict) -> tuple[str, str, bool]:
        """Locate an active or completed download matching an unblocked entry.

        Returns ``(client_id, download_id, is_completed)`` or ``("", "", False)``.
        """
        entry_id = str(entry.get("id") or "").strip().lower()
        btih = entry_id[5:] if entry_id.startswith("btih:") else ""
        wanted_id = str(entry.get("download_id") or "").strip().lower()
        wanted_title = str(entry.get("title") or "").strip().casefold()
        preferred_client = str(entry.get("download_client") or "").strip()

        def _matches(row: dict) -> bool:
            rid = str(row.get("id") or row.get("hash") or "").strip().lower()
            rname = str(row.get("name") or "").strip().casefold()
            if wanted_id and rid and rid == wanted_id:
                return True
            if btih and rid and rid == btih:
                return True
            if wanted_title and rname and rname == wanted_title:
                return True
            return False

        # Prefer completed downloads first so an already-finished transfer can
        # be re-queued and imported immediately.
        for client in self.clients:
            cid = str(getattr(client, "client_id", "") or getattr(client, "name", "") or "")
            if preferred_client and cid and cid != preferred_client:
                continue
            try:
                completed_fn = getattr(client, "completed", None)
                if callable(completed_fn):
                    for item in completed_fn() or []:
                        if isinstance(item, dict) and _matches(item):
                            rid = str(item.get("id") or item.get("hash") or wanted_id or btih).lower()
                            return cid or preferred_client, rid, True
            except Exception as exc:  # noqa: BLE001 - best-effort recovery lookup
                log.debug("unblock completed lookup failed on %s: %s", cid, exc)
            try:
                active_fn = getattr(client, "torrents", None)
                if callable(active_fn):
                    for item in active_fn() or []:
                        if isinstance(item, dict) and _matches(item):
                            rid = str(item.get("id") or item.get("hash") or wanted_id or btih).lower()
                            return cid or preferred_client, rid, False
            except Exception as exc:  # noqa: BLE001 - best-effort recovery lookup
                log.debug("unblock active lookup failed on %s: %s", cid, exc)
        return "", "", False

    def unblock_and_recover(self, entry_id: str) -> dict:
        """Lift a blocklist entry and recover any live/completed download (#369)."""
        entry = self.blocklist.get(entry_id) or self.store.get_item("blocklist", entry_id)
        self.blocklist.remove(entry_id)
        removed = self.store.delete_item("blocklist", entry_id)
        if not removed:
            return {"deleted": False, "requeued": False, "wanted": False, "message": "Entry not found"}

        requeued = False
        returned_wanted = False
        imported = 0
        if isinstance(entry, dict):
            title = str(entry.get("title") or "").strip()
            game = str(entry.get("game") or title).strip()
            platform = str(entry.get("platform") or "").strip()
            client_id, dl_id, is_completed = self._find_client_download_for_block(entry)
            if client_id and dl_id:
                with self.store._lock:
                    already = any(
                        (q.download_id and q.download_id.lower() == dl_id)
                        or (q.release_id and q.release_id == str(entry_id)
                            and q.state in ("queued", "grabbed", "import-review"))
                        for q in self.queue
                    )
                if not already:
                    self.store.enqueue(QueueItem(
                        game=game or title,
                        platform=platform,
                        release=title or game,
                        seeders=0,
                        state="grabbed",
                        detail="re-queued after unblock",
                        indexer=str(entry.get("indexer") or ""),
                        size=int(entry.get("size") or 0),
                        release_id=str(entry_id),
                        download_client=client_id,
                        download_id=dl_id,
                        manual=bool(entry.get("manual", False)),
                    ))
                requeued = True
                if is_completed:
                    try:
                        done = self.import_finished()
                        imported = len(done) if isinstance(done, list) else 0
                    except Exception as exc:  # noqa: BLE001 - row is already re-queued
                        log.warning("import after unblock failed for %r: %s", title, exc)
            elif game and platform:
                self.store.want(game, platform)
                returned_wanted = True

        if imported:
            msg = f"Unblocked and imported ({imported} file(s))."
        elif requeued:
            msg = "Unblocked and re-queued in Activity for import."
        elif returned_wanted:
            msg = "Unblocked and returned to Wanted."
        else:
            msg = "Removed from blocklist."
        return {
            "deleted": True,
            "requeued": requeued,
            "imported": imported,
            "wanted": returned_wanted,
            "message": msg,
        }

    def unblock(self, entry_id: str) -> bool:
        return bool(self.unblock_and_recover(entry_id).get("deleted"))

    def notify(self, message) -> list[dict]:
        """Fan out, and never let a failure here matter.

        The delivery is a courtesy; the import is the work.
        """
        try:
            return self.notifier.send(message)
        except Exception as exc:
            log.warning("notification fan-out failed: %s", exc)
            return []

    def tag(self, item_id: str, add=None, remove=None) -> list[str]:
        """Set the tags on one library item."""
        tags = self.store.settings.setdefault("_tags", {})
        merged = merge_tags(tags.get(str(item_id)) or [], add, remove)
        if merged:
            tags[str(item_id)] = merged
        else:
            tags.pop(str(item_id), None)
        self.store.save()
        return merged

    def tags_for(self, item_id: str) -> list[str]:
        return list((self.store.settings.get("_tags") or {}).get(str(item_id))
                    or [])

    def scan(self, directory: str, *, offset: int = 0, limit: int = 2000) -> dict:
        """Manual import: what is already on disk that ROMarr could adopt."""
        from .sniff import identify_file, looks_hollow

        try:
            result = scan_directory(directory, PLATFORMS, self.dats, offset=offset, limit=limit, dat_platform=self._dat_platform)
        except Exception as exc:  # noqa: BLE001 - never fail silently with 500
            log.warning("manual import scan failed for %r: %s", directory, exc, exc_info=True)
            return {
                "candidates": [],
                "skipped": 0,
                "warnings": [],
                "error": f"Manual import scan failed for {directory or '(empty path)'}: {exc.__class__.__name__}: {exc}",
            }
        rows = []
        warnings = list(getattr(result, "warnings", []) or [])
        for candidate in result.candidates:
            row = vars(candidate).copy()
            # One small read per candidate, and it settles two different
            # problems: a file whose name lies, and a file whose extension is
            # honest but shared.
            try:
                sniffed = identify_file(row.get("path", ""))
            except OSError as exc:
                log.warning("manual import header sniff failed for %s: %s", row.get("path", ""), exc)
                if len(warnings) < 20:
                    warnings.append(f"Could not inspect header for {row.get('filename', '')}: {exc.strerror or exc}")
                sniffed = None
            guessed = row.get("platform", "")
            if sniffed is not None and sniffed.platform == guessed:
                # The guess was right, but on a shared extension it was still
                # a guess. Say what confirmed it instead of asking the operator
                # to confirm something we are now certain of.
                if len(_claimants(row.get("filename", ""))) > 1:
                    row["reason"] = sniffed.detail + " — confirmed by the header"
                    row["header_chose"] = sniffed.platform
            elif sniffed is not None:
                claimants = _claimants(row.get("filename", ""))
                if sniffed.platform in claimants:
                    # The extension is shared and detection had to pick one.
                    # `.bin` alone is claimed by twenty platforms, so the
                    # first-listed guess is barely better than a coin toss --
                    # and the header knows. Correcting is the whole point of
                    # reading it.
                    row["platform"] = sniffed.platform
                    row["reason"] = (f"{sniffed.detail} — chosen over "
                                     f"{len(claimants)} platforms sharing this "
                                     f"extension")
                    row["header_chose"] = sniffed.platform
                elif not _same_family(sniffed.platform, guessed):
                    # Not a claimant at all: the name is simply wrong. Flagged,
                    # never silently overridden -- an operator may know better.
                    row["header_says"] = sniffed.platform
                    row["header_detail"] = sniffed.detail
            # A file can be the right size, the right name and completely
            # empty. Nothing else in the pipeline notices, because every check
            # upstream is about identity rather than content.
            try:
                hollow = looks_hollow(row.get("path", ""))
            except OSError:
                hollow = ""
            if hollow:
                row["hollow"] = hollow
            rows.append(row)
        return {
            "candidates": rows,
            "skipped": result.skipped,
            "offset": offset,
            "next_offset": result.next_offset,
            "warnings": warnings,
            "error": result.error,
        }

    @staticmethod
    def _remove_imported(destination: Path) -> None:
        """Undo a write that turned out to need forcing.

        Verification happens against the archive before the copy, but a plain
        file on disk is verified from what landed -- so a refusal can arrive
        after the write. Leaving it there would put a rejected dump in the
        library for somebody to find later and wonder about.
        """
        import shutil
        try:
            if destination.is_dir():
                shutil.rmtree(destination)
            elif destination.exists():
                destination.unlink()
        except OSError as err:
            log.warning("could not roll back %s: %s", destination, err)

    @contextmanager
    def _scanned_manual_source(self, source: Path, platform):
        """Scan private copies of every selected loose disc member before import."""
        import shutil
        import tempfile
        from .library import _PathSource
        enabled = any(self.store.settings.get(key) for key in (
            "clamav_enabled", "scanner_defender_enabled", "scanner_mwm_enabled",
            "scanner_vt_enabled"))
        if not enabled:
            yield source, None
            return
        with tempfile.TemporaryDirectory(prefix=".manual-scan-", dir=self.store.path.parent) as scratch:
            stage = Path(scratch) / source.name
            if source.suffix.lower() in (".cue", ".gdi") and source.is_file():
                origin = _PathSource(source.parent)
                chosen = next((group for group in origin.rom_sets(platform)
                               if group.primary == source.name), None)
                if chosen is None:
                    raise ValueError("Could not resolve the selected disc set")
                stage.mkdir()
                root = source.parent.resolve()
                for member in chosen.members:
                    original = source.parent / member
                    if not original.resolve().is_relative_to(root) or original.is_symlink():
                        raise ValueError("Disc member escapes its source directory")
                    destination = stage / member
                    if not destination.resolve().is_relative_to(stage.resolve()):
                        raise ValueError("Disc member escapes its staging directory")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(original, destination)
            elif source.is_dir():
                if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
                    raise ValueError("Manual scan source cannot contain symbolic links")
                shutil.copytree(source, stage)
            else:
                if source.is_symlink():
                    raise ValueError("Manual scan source cannot be a symbolic link")
                shutil.copyfile(source, stage)
            refusal = self._virus_check(stage, source.name, platform, None)
            yield stage, refusal

    def adopt(self, path: str, platform_slug: str = "", *,
              force: bool = False, require_verified: bool = False,
              friend_request: tuple[str, str, str] | None = None) -> dict:
        """Admit a manual import only while the standard LXC service can keep running."""
        from . import lxc_update

        with lxc_update.manual_import_slot(self.store.path) as admitted:
            if not admitted:
                return {"ok": False, "reason": "An LXC update is stopping ROMarr. Try again later."}
            return self._adopt(path, platform_slug, force=force, require_verified=require_verified,
                               friend_request=friend_request)

    def _adopt(self, path: str, platform_slug: str = "", *,
               force: bool = False, require_verified: bool = False,
               friend_request: tuple[str, str, str] | None = None) -> dict:
        """Import one file the operator picked out of a manual-import scan.

        Separate from `import_finished` because the two have different
        authorities. That one acts on a download ROMarr asked for, and can
        infer the platform from the request that started it. This one acts on
        a file somebody pointed at, so the operator's platform choice wins over
        the guess -- they can see the file and ROMarr cannot.

        `force` is what makes a BAD_DUMP importable. It is deliberately a
        separate argument rather than a mode: the operator may have chosen
        to keep bytes that differ from a known dump. The import history records
        the original verdict and the override.
        """
        from .dat import BAD_DUMP, VERIFIED

        source = Path(path)
        if not source.exists():
            return {"ok": False, "reason": f"{path} does not exist"}

        clean_slug = str(platform_slug or "").strip()
        if clean_slug:
            platform = resolve(clean_slug)
            if platform is None:
                return {"ok": False, "reason": f"unknown platform {clean_slug!r}"}
        else:
            platform = None
            # Fall back to the scan's own guess, so a caller that trusts
            # ROMarr's detection does not have to restate it.
            guess = scan_directory(str(source.parent), PLATFORMS, self.dats, dat_platform=self._dat_platform)
            for candidate in guess.candidates:
                if candidate.filename == source.name:
                    platform = resolve(candidate.platform)
                    break
        if platform is None:
            return {"ok": False,
                    "reason": "could not tell which platform this belongs to; "
                              "choose one"}

        # The bytes get a say before anything is filed. A ROM renamed by hand
        # or by a release group is otherwise filed under whatever its name
        # claimed, and the symptom appears much later as a game that will not
        # boot. Reported rather than enforced: the operator picked this
        # platform and may have a reason, so this is a warning attached to the
        # result, not a refusal.
        from .sniff import disagrees_with

        mismatch = disagrees_with(source, platform.slug)
        target = self.library_for(platform.slug)
        if target is None:
            return {"ok": False,
                    "reason": "no library configured to import into"}
        target_cfg, target_lib = target
        label = target_cfg.get("name") or getattr(target_lib, "name", "library")
        target_folders = self.platform_folders(target_cfg)
        requested_game = friend_request[0] if friend_request and not friend_request[2] else None
        catalog_platforms = ({dat.name: self._dat_platform(dat.name) for dat in self.dats.dats}
                             if requested_game else None)

        import_platform = replace(
            platform, extensions=(*platform.extensions, *MANUAL_EXTENSIONS.get(platform.slug, ())))
        suffix = source.suffix.lower()
        if self.dats is not None and source.is_file() and suffix and suffix not in import_platform.extensions:
            from .dat import file_hash_variants
            from .library import is_archive_name

            # A checksum in a DAT for this platform can authorize an unusual
            # suffix without opening directory or archive selection to it.
            from .selection import _is_extra
            if not (_is_extra(source.name) or is_archive_name(source.name)):
                try:
                    known = source.stat().st_size <= platform.max_size and any(
                        self._dat_platform(match.dat) == platform.slug
                        for hashes in file_hash_variants(source)
                        for match in self.dats.verified_candidates(**hashes))
                except OSError:
                    known = False
                if known:
                    import_platform = replace(import_platform,
                                              extensions=(*import_platform.extensions, suffix))

        try:
            with self._scanned_manual_source(source, platform) as (staged_source, scan_refusal):
                if scan_refusal is not None:
                    return {**scan_refusal, "refused": [{
                        "file": source.name, "reason": scan_refusal["reason"],
                        "needs_force": False}], "imported": []}
                outcomes = import_rom(staged_source, import_platform, self.library_root(target_cfg),
                                      dats=self.dats,
                                      require_verified=require_verified,
                                      disc_client=self._disc_match_client(platform.slug),
                                      rename=bool(self.store.settings.get("rename_on_import", True)),
                        prefer_hardlinks=staged_source == source and bool(self.store.settings.get("prefer_hardlinks", False)),
                                      switch_extras=bool(self.store.settings.get("switch_attach_extras", True)),
                                      package_folders=self._package_folders(target_cfg),
                                      layout=self.library_layout(target_cfg),
                                      translation=is_translation(source.name),
                                      platform_folders=target_folders,
                                      requested_game=requested_game,
                                      catalog_platforms=catalog_platforms,
                                      staged_scan=self._extracted_scanner(source.name, platform, None),
                                      **self._import_hash_options())
        except (OSError, ValueError) as err:
            reason = f"could not prepare scanned import: {err}"
            return {"ok": False, "reason": reason, "imported": [], "refused": [
                {"file": source.name, "reason": reason, "needs_force": False}]}

        imported, refused = [], []
        for outcome in outcomes:
            verdict = outcome.verification
            status = getattr(verdict, "status", None)

            # The rule that matters, and the one most likely to be got wrong:
            # UNKNOWN means "not in the DAT you loaded", which is the normal
            # state for homebrew, translations, and anything newer than your
            # DAT. It is not evidence of a problem and never needs forcing.
            # Only BAD_DUMP -- a hash mismatch against a known ROM -- does.
            if status == BAD_DUMP and not force:
                refused.append({
                    "file": outcome.destination and str(outcome.destination)
                            or source.name,
                    "verdict": status,
                    "detail": getattr(verdict, "detail", ""),
                    "reason": "bad dump: the SHA-1 conflicts with the identified DAT entry."
                              " Import anyway only if you expect the difference.",
                    "needs_force": True,
                })
                # Undo the write: refusing after landing the file leaves a
                # rejected dump in the library for somebody to find later.
                if outcome.ok and outcome.destination:
                    self._remove_imported(outcome.destination)
                continue

            if not outcome.ok:
                refused.append({"file": source.name, "verdict": status,
                                "reason": outcome.reason, "needs_force": False})
                continue

            forced = force and status == BAD_DUMP
            self._index_hash(verdict, platform.slug, source.stem,
                             outcome.destination, sha1=outcome.sha1)
            self._identify_after_import(verdict, platform.slug, source.stem,
                                        outcome.destination, target_cfg)
            self.store.record(Event(
                kind="imported", game=source.stem, platform=platform.slug,
                release=source.name, library=label,
                indexer=f"Friend: {friend_request[1]}" if friend_request else "",
                detail=(f"{'P2P import' if friend_request else 'manual import'} "
                        f"({'FORCED over ' + str(status) if forced else status or 'unknown'})"
                        f": {outcome.destination} ({outcome.import_method or 'copy'}) {outcome.fallback_reason}")))
            self._compress_after_import(outcome.destination, platform.slug, source.stem, target_cfg)
            imported.append({
                "file": str(outcome.destination),
                "verdict": status,
                "forced": forced,
                **({"disc_sha1": verdict.disc_sha1} if getattr(verdict, "disc_sha1", "") else {}),
                "import_method": outcome.import_method,
                "fallback_reason": outcome.fallback_reason,
            })

        if imported and not refused and friend_request:
            identities = _fulfil_identities("", outcomes) - {""}
            for wanted in list(self.store.wanted):
                if wanted.platform != platform.slug or not any(
                        _titles_are_same(wanted.game, identity) for identity in identities):
                    continue
                if platform.slug not in PACKAGE_PLATFORMS:
                    self.store.fulfil(wanted.game, platform.slug)
                    continue
                request = QueueItem(wanted.game, platform.slug, source.name, 0,
                                    "imported", manual=True)
                self._settle_parts(request, platform, outcomes,
                                   self._pending_parts(request, platform))
        if imported and self.store.settings.get("rescan_after_import", True):
            self._rescan_library(target_lib, target_cfg, platform.slug,
                                 platform_folders=target_folders)
        self.store.save()

        result = {
            "ok": bool(imported) and not refused,
            "platform": platform.slug,
            "library": label,
            "imported": imported,
            "refused": refused,
        }
        if mismatch is not None:
            result["header_says"] = mismatch.platform
            result["header_detail"] = mismatch.detail
        return result

    # ------------------------------------------------------- collections --

    def _present_titles(self, platform_slug: str = "", dat: Dat | None = None,
                        *, scan: dict | None = None) -> dict[str, str]:
        """Read the platform folders or the cached shelf, keyed by DAT title."""
        from .audit_archive import ZIP_ARCHIVES, archive_file_stamp, single_zip_fingerprint
        from .collections import PRESENT_UNKNOWN, PRESENT_VERIFIED, PRESENT_BAD
        from .dat import nds_padded_size, zero_blocks
        from zlib import crc32

        platform = resolve(platform_slug) if platform_slug else None
        slug = platform.slug if platform else platform_slug
        audited = self._archive_audit_hashes.get(slug, {})
        dat_games = dat.games if dat is not None else ()
        names: dict[str, str | None] = {}
        fingerprints: dict[tuple[int, str], str | None] = {}
        sha1_titles: dict[str, str | None] = {}
        md5_titles: dict[str, str | None] = {}
        crc_only_titles: set[str] = set()

        def name_key(name: str) -> str:
            return unicodedata.normalize("NFC", name).casefold()

        for name in dat_games:
            key = name_key(name)
            names[key] = None if key in names else name
        if platform and not platform.archive_is_the_rom and dat is not None:
            for game in dat.games.values():
                for rom in game.roms:
                    single = len(game.roms) == 1
                    if audited:
                        if rom.sha1:
                            sha1 = rom.sha1.lower()
                            sha1_titles[sha1] = game.name if single and sha1 not in sha1_titles else None
                        if rom.md5:
                            md5 = rom.md5.lower()
                            md5_titles[md5] = (game.name if single and not rom.sha1
                                               and md5 not in md5_titles else None)
                        if single and not rom.sha1 and not rom.md5:
                            crc_only_titles.add(game.name)
                    if rom.size > 0 and rom.crc:
                        key = (rom.size, rom.crc.lower())
                        # A shared fingerprint or one track of a larger set
                        # cannot identify a complete DAT entry.
                        fingerprints[key] = (
                            game.name if single and key not in fingerprints else None)

        fingerprint_sizes = {size for size, _ in fingerprints}


        def audited_title(hashes: tuple[dict, ...]) -> str | None:
            # Keep the DAT's strongest available identity. A known collision
            # or multi-file entry at that level cannot fall back to a weaker hash.
            for algorithm, titles in (("sha1", sha1_titles), ("md5", md5_titles)):
                matches = {titles[digest[algorithm]] for digest in hashes
                           if digest[algorithm] in titles}
                if matches:
                    return matches.pop() if len(matches) == 1 else None
            matches = set()
            for digest in hashes:
                key = (digest["size"], digest["crc"])
                if key in fingerprints:
                    name = fingerprints[key]
                    if name is None or name in crc_only_titles:
                        matches.add(name)
            return matches.pop() if len(matches) == 1 else None

        def match_zip(member: tuple[int, str, str]) -> str | None:
            size, crc, suffix = member
            key = (size, crc)
            if key in fingerprints:
                return fingerprints[key]
            if slug == "nds":
                padded = nds_padded_size(suffix, size)
                if padded in fingerprint_sizes:
                    value = int(crc, 16)
                    for block in zero_blocks(padded - size):
                        value = crc32(block, value)
                    return fingerprints.get((padded, f"{value:08x}"))
            return None

        verdicts: dict[str, str] = {}
        for event in self.store.events:
            if (event.kind != "imported" or not event.game
                    or (slug and event.platform != slug)):
                continue
            detail = (event.detail or "").lower()
            # "— unverified: not in any loaded DAT" (#505) contains "verified";
            # it is an unknown dump, never a verified one.
            if "verified" in detail and "unverified" not in detail:
                verdicts[name_key(event.game)] = PRESENT_VERIFIED
            elif "bad-dump" in detail or "bad dump" in detail:
                verdicts[name_key(event.game)] = PRESENT_BAD

        present: dict[str, str] = {}

        def note(name: str) -> bool:
            if dat is not None and name not in dat_games:
                name = names.get(name_key(name))
            if not name:
                return False
            if present.get(name) != PRESENT_VERIFIED:
                present[name] = verdicts.get(name_key(name), PRESENT_UNKNOWN)
            return True

        folders = []
        if platform:
            for cfg, _ in self.game_libraries:
                folder = platform_dir(self.library_root(cfg), slug,
                                      layout=self.library_layout(cfg),
                                      platform_folders=self.platform_folders(cfg))
                row = {"path": str(folder), "files": None}
                folders.append(row)
                try:
                    if not folder.is_dir():
                        continue
                    # A private `.romarr-import-*` folder (an import or a
                    # repack unpack in progress) is not part of the library.
                    entries = [p for p in folder.rglob("*") if p.is_file()
                               and not p.relative_to(folder).parts[0].startswith(".romarr-import-")]
                except OSError:
                    continue
                row["files"] = len(entries)
                for entry in entries:
                    cached = audited.get(entry) if dat is not None else None
                    if cached:
                        stamp, hashes = cached
                        try:
                            unchanged = not entry.is_symlink() and archive_file_stamp(entry.stat()) == stamp
                        except OSError:
                            unchanged = False
                        if unchanged and (name := audited_title(hashes)):
                            present[name] = PRESENT_VERIFIED
                            continue
                    # Also count folders named for disc sets and nested ROMs.
                    if (not note(entry.stem) and entry.suffix.lower() in ZIP_ARCHIVES
                            and fingerprints
                            and (fingerprint := single_zip_fingerprint(entry))
                            and (name := match_zip(fingerprint))):
                        # Central directory metadata identifies the dump. Only a
                        # full read can verify that the payload is intact.
                        present.setdefault(name, PRESENT_UNKNOWN)
                    for parent in entry.relative_to(folder).parents:
                        if parent != Path("."):
                            note(parent.name)

        on_disk = any(row["files"] is not None for row in folders)
        cached_rows = 0
        if not on_disk and (platform or not slug):
            games = self._library_cache[0] or ()
            for game in games:
                if not self._is_local(game) or (platform and self._slug_of(game) != slug):
                    continue
                note(game.name)
                cached_rows += 1
        if scan is not None:
            scan.update(folders=folders, used_cache=not on_disk,
                        cached_rows=cached_rows)
        return present

    def dat_names(self) -> list[str]:
        return [d.name for d in self.dats.dats if d.name]

    _RECONCILE_CACHE_MAX = 50_000
    _reconcile_save_lock = threading.Lock()

    def _reconcile_cache_path(self) -> Path | None:
        """Where the reconcile hashes outlive a restart: beside the state file."""
        state = getattr(getattr(self, "store", None), "path", None)
        return Path(state).with_name("reconcile-hashes.json") if state else None

    def _reconcile_cache(self):
        """The reconcile hash cache and its lock, loaded from disk once.

        Kept only in memory, a restart made the first import on a platform
        re-read and re-hash every file in that platform's folder, which over
        a NAS is the whole shelf's worth of traffic (#545).
        """
        cache = getattr(self, "_reconcile_hash_cache", None)
        lock = getattr(self, "_reconcile_cache_lock", None)
        if cache is None or lock is None:
            cache, lock = OrderedDict(), threading.Lock()
            self._reconcile_hash_cache = cache
            self._reconcile_cache_lock = lock
        if getattr(self, "_reconcile_cache_loaded", False):
            return cache, lock
        self._reconcile_cache_loaded = True
        self._reconcile_cache_dirty = False
        path = self._reconcile_cache_path()
        try:
            rows = json.loads(path.read_text(encoding="utf-8")) if path else []
        except (OSError, ValueError):
            rows = []
        with lock:
            for row in rows[-self._RECONCILE_CACHE_MAX:] if isinstance(rows, list) else []:
                try:
                    key, hashes = row
                    cache.setdefault(
                        (str(key[0]), bool(key[1]), int(key[2]), int(key[3]), int(key[4])),
                        tuple(dict(h) for h in hashes))
                except (TypeError, ValueError, IndexError):
                    continue
        return cache, lock

    def _save_reconcile_hashes(self) -> None:
        """Write the reconcile hash cache when a walk added to it."""
        if not getattr(self, "_reconcile_cache_dirty", False):
            return
        path = self._reconcile_cache_path()
        if path is None:
            return
        cache, lock = self._reconcile_cache()
        # One writer at a time from snapshot to rename, each with its own
        # temp file, so two reconciles never publish a half-written cache.
        with self._reconcile_save_lock:
            with lock:
                if not getattr(self, "_reconcile_cache_dirty", False):
                    return
                rows = [[list(key), list(hashes)] for key, hashes in cache.items()]
                self._reconcile_cache_dirty = False
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(
                        mode="w", encoding="utf-8", dir=path.parent,
                        prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
                    tmp = Path(handle.name)
                    json.dump(rows, handle)
                tmp.replace(path)
                tmp = None
            except (OSError, TypeError, ValueError) as err:
                log.warning("could not save reconcile hashes: %s", err.__class__.__name__)
                with lock:
                    self._reconcile_cache_dirty = True
            finally:
                if tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)

    def _reconcile_file_hashes(self, path: Path, platform) -> tuple[dict, ...]:
        """Return streamed DAT hashes for every member of ``path``.

        Caches computed hash dicts by ``(path, archive_is_the_rom, size,
        mtime_ns, ctime_ns)`` so repeated reconciles skip rehashing unchanged
        library files while still re-evaluating ``self.dats`` on DAT reloads.
        """
        from .library import _source_for

        st = path.stat()
        archive_as_rom = bool(getattr(platform, "archive_is_the_rom", False))
        sig = (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        cache_key = (str(path), archive_as_rom, *sig)

        cache, lock = self._reconcile_cache()

        with lock:
            cached = cache.get(cache_key)
            if cached is not None:
                cache.move_to_end(cache_key)
                return cached

        source = _source_for(path, platform)
        computed: list[dict] = []
        complete = True
        for member in source.names():
            suffix = Path(member.replace("\\", "/")).suffix
            hashes = source.hash(member, suffix=suffix)
            if hashes is None:
                complete = False
                continue
            computed.append(hashes)
        result = tuple(computed)

        st_after = path.stat()
        if complete and (st_after.st_size, st_after.st_mtime_ns, st_after.st_ctime_ns) == sig:
            with lock:
                cache[cache_key] = result
                cache.move_to_end(cache_key)
                self._reconcile_cache_dirty = True
                while len(cache) > self._RECONCILE_CACHE_MAX:
                    cache.popitem(last=False)
        return result

    def reconcile_platform(self, platform_slug: str = "") -> dict:
        """Drop Wanted entries whose verified dump is already in the library.

        Closes the aliasing gap (#85/#87): a wanted title can differ from the
        imported file's name in punctuation, word order or region tags, so it
        survives every import and stays on the Missing tab even though the
        bytes are present and hash-verified. Walks the platform's library dir,
        stream-verifies each file against the loaded DATs, and fulfils any
        same-platform wanted title that maps to a verified dump. Runs after
        each import (scoped to the importing platform) and via
        ``POST /api/v1/collection/reconcile``.
        """
        from .dat import VERIFIED as _VERIFIED

        platform = resolve(platform_slug)
        if platform is None:
            return {"ok": False,
                    "error": f"unknown platform {platform_slug!r}",
                    "platform": platform_slug, "dropped": 0}

        if self.dats is None or (hasattr(self.dats, "dats") and not self.dats.dats):
            return {"ok": True, "platform": platform_slug,
                    "verified": 0, "dropped": [], "count": 0}
        # The walk exists to drop Wanted titles. With none left on this
        # platform it can only read the whole platform folder for nothing,
        # which on a NAS after every import was a flood of reads (#545).
        if not any(w.platform == platform.slug for w in list(self.store.wanted)):
            return {"ok": True, "platform": platform_slug, "verified": 0,
                    "dropped": [], "count": 0, "skipped": "nothing wanted on this platform"}

        verified_titles: set[str] = set()
        for cfg, _ in self.game_libraries:
            folder = platform_dir(self.library_root(cfg), platform_slug,
                                  layout=self.library_layout(cfg),
                                  platform_folders=self.platform_folders(cfg))
            if not folder.is_dir():
                continue
            for path in folder.rglob("*"):
                if not path.is_file():
                    continue
                if any(part.startswith((repack_unpack.STAGING_PREFIX, ".romarr-partial-"))
                       for part in path.relative_to(folder).parts[:-1]):
                    # A private unpack or conversion stage is not the library:
                    # a file in one that never imported must not fulfil Wanted.
                    continue
                try:
                    for hashes in self._reconcile_file_hashes(path, platform):
                        match = self.dats.lookup(**hashes)
                        if match.status == _VERIFIED and match.game:
                            verified_titles.add(match.game)
                except Exception:  # noqa: BLE001 - one bad file must not stop it
                    continue

        self._save_reconcile_hashes()
        dropped: list[list[str]] = []
        for w in list(self.store.wanted):
            if w.platform != platform_slug:
                continue
            wanted_key = _title_key(w.game)
            if not wanted_key:
                continue
            if any(_titles_are_same(w.game, vt) for vt in verified_titles):
                self.store.fulfil(w.game, w.platform)
                dropped.append([w.game, w.platform])
        if dropped:
            self.store.save()
        return {"ok": True, "platform": platform_slug,
                "verified": len(verified_titles), "dropped": dropped,
                "count": len(dropped)}

    def _package_folders(self, cfg) -> bool:
        """Whether imports into this library file packages as RomM game folders.

        `<Title>/update/` and `<Title>/dlc/` are RomM's convention. Frontend
        libraries such as RetroBat expect flat system folders, so they keep it.
        """
        return (bool(self.store.settings.get("game_package_folders", True))
                and str((cfg or {}).get("type", "")) in GAME_FOLDER_LIBRARIES)

    def _pending_parts(self, queue_item, platform) -> "PendingParts":
        """The package parts still asked for, and whether Wanted watches them.

        The queued request's parts plus the Wanted entry's, read before an
        import fulfils anything, so a part requested while the download was
        running is not lost. An empty selection means the game itself; a
        release grabbed by hand with no parts named asks for nothing more.
        """
        if queue_item is None or platform.slug not in PACKAGE_PLATFORMS:
            return PendingParts(set(), True)
        pending = _asked(queue_item.parts) if queue_item.parts or not queue_item.manual else set()
        monitored = True
        key = queue_item.game.casefold()
        for item in list(self.store.wanted):
            if item.platform == platform.slug and item.game.casefold() == key:
                pending |= _asked(item.parts)
                monitored = item.monitored
        return PendingParts(pending, monitored)

    def _retain_updates(self, game: str, platform, outcomes, label: str = "") -> list[str]:
        """Remove updates older than the newest `keep_update_versions`.

        Only folders this import filed an update into are looked at, and the
        files it just wrote are never removed. Off (0) by default.
        """
        try:
            keep = update_retention.parse_keep(self.store.settings.get(update_retention.SETTING_KEY, 0))
        except ValueError:
            return []
        if keep <= 0 or platform.slug not in PACKAGE_PLATFORMS:
            return []
        written = [Path(o.destination) for o in outcomes if o.ok and o.destination]
        folders = [p.parent for p in written
                   if imported_role(p, game, platform.slug) == "update"]
        if not folders:
            return []
        removed, failed = update_retention.prune(folders, keep, platform.slug, protect=written)
        for path in removed:
            self.store.record(Event(kind="update", game=game, platform=platform.slug,
                                    release=path.name, library=label,
                                    detail=f"older update removed (keeping the newest {keep})"))
        for path, error in failed:
            log.warning("could not remove superseded update %s: %s", path, error)
        return [p.name for p in removed]

    def _settle_parts(self, queue_item, platform, outcomes, pending: "PendingParts") -> None:
        """Leave on Wanted exactly the asked-for package parts the import did not bring.

        What arrived is read from the imported files (header, RomM folder,
        name), never from the release title. A request answered in full is
        dropped from Wanted even when its title did not match the download.
        """
        if not pending.asked:
            return
        arrived = {imported_role(o.destination, queue_item.game, platform.slug)
                   for o in outcomes if o.ok and o.destination}
        missing = tuple(p for p in PARTS if p in pending.asked and p not in arrived)
        self.store.settle_parts(queue_item.game, platform.slug, missing, monitored=pending.monitored)
        if missing:
            self.store.record(Event(kind="wanted", game=queue_item.game, platform=platform.slug,
                                    detail=f"still wanted: {describe_parts(missing)}"))

    def collection_plan(self, dat_name: str = "", platform: str = "",
                        **policy_kw) -> dict:
        """The set report: expected, present, missing, and why each dump won."""
        from .collections import Policy, build_plan

        dat = next((d for d in self.dats.dats if d.name == dat_name),
                   None) or (self.dats.dats[0] if self.dats.dats else None)
        if dat is None:
            return {"error": "no DAT loaded. Point DAT_PATH at a No-Intro or "
                             "Redump directory, or add one under Settings."}

        regions = tuple(r.lower() for r in
                        (policy_kw.get("regions")
                         or self.store.settings.get("preferred_regions")
                         or ("usa", "world", "europe", "japan")))
        # `.get(key, default)` returns None when the caller passed None
        # explicitly, which is exactly what the HTTP route does for an absent
        # query parameter -- and frozenset(None) is a 500. The plan worked
        # in-process and failed over HTTP for precisely this reason.
        exclude = policy_kw.get("exclude")
        if exclude is None:
            exclude = ("proto", "beta", "demo", "hack", "translation",
                       "unlicensed")
        translation_policy = (policy_kw.get("translation_policy")
                              or self.store.settings.get("translation_policy")
                              or "exclude")
        translation_langs = (policy_kw.get("translation_langs")
                             or self.store.settings.get("translation_langs")
                             or ("en",))
        if isinstance(translation_langs, str):
            translation_langs = [c for c in translation_langs.split(",") if c]
        from .collections import normalise_lang
        translation_langs = tuple(dict.fromkeys(
            normalise_lang(c) for c in translation_langs if str(c).strip()))
        raw_pref_langs = (
            policy_kw["preferred_languages"]
            if policy_kw.get("preferred_languages") is not None
            else self.store.settings.get("preferred_languages") or ()
        )
        if isinstance(raw_pref_langs, str):
            raw_pref_langs = [c for c in raw_pref_langs.split(",")
                              if c.strip()]
        preferred_languages = tuple(dict.fromkeys(
            normalise_lang(c) for c in raw_pref_langs if str(c).strip()))
        region_mode = str(policy_kw.get("region_mode")
                          or self.store.settings.get("region_mode")
                          or "prefer").lower()
        policy = Policy(
            regions=regions,
            one_game_one_rom=bool(policy_kw.get("one_game_one_rom", True)),
            exclude=frozenset(exclude),
            translation_policy=str(translation_policy),
            translation_langs=translation_langs,
            region_mode=region_mode if region_mode in ("prefer", "strict")
            else "prefer",
            preferred_languages=preferred_languages,
        )
        scan: dict = {}
        present = self._present_titles(platform, dat, scan=scan)
        plan = build_plan(dat, present, policy)
        return {
            "dat": plan.dat,
            "dat_version": plan.dat_version,
            "platform": platform,
            "counts": plan.counts(),
            "library_scan": scan,
            "policy": {"regions": list(policy.regions),
                       "one_game_one_rom": policy.one_game_one_rom,
                       "exclude": sorted(policy.exclude),
                       "translation_policy": policy.translation_policy,
                       "translation_langs": list(policy.translation_langs),
                       "preferred_languages": list(policy.preferred_languages),
                       "region_mode": policy.region_mode},
            "titles": [
                {"name": t.name, "parent": t.parent, "status": t.status,
                 "why": t.chosen_because,
                 "discarded": [{"name": n, "why": w} for n, w in t.discarded],
                 "outside_preference": t.outside_preference,
                 "translation": t.is_translation}
                for t in plan.titles
            ],
            "unknown_language_titles": [
                {"name": t.name, "parent": t.parent, "status": t.status,
                 "why": t.chosen_because,
                 "outside_preference": t.outside_preference}
                for t in plan.unknown_language_titles
            ],
        }

    def _batches(self) -> dict:
        from .collections import Batch
        return {raw["id"]: Batch.from_dict(raw)
                for raw in self.store.list_items("batches")}

    def collection_start(self, dat_name: str, platform: str = "",
                         per_pass: int = 5, **policy_kw) -> dict:
        """Queue every missing title from a plan, resumably."""
        import uuid

        from .collections import Batch, BATCH_PENDING

        # Every title in a set is requested for ONE platform. With none, the
        # request has nowhere to go: each one failed as "unknown platform"
        # and the batch still read 100% done. Default to the DAT's own
        # platform, and refuse plainly when that cannot be worked out.
        dat_name, dat_error = self._loaded_dat_name(str(dat_name or ""))
        if dat_error:
            return {"error": dat_error}
        platform = str(platform or "").strip()
        if not platform:
            platform = self._dat_platform(dat_name)
        chosen = resolve(platform) if platform else None
        if chosen is None:
            return {"error": "pick the platform this DAT is for before "
                             "requesting a set; ROMarr could not work it "
                             "out from the DAT's name"}
        platform = chosen.slug
        plan = self.collection_plan(dat_name, platform, **policy_kw)
        if plan.get("error"):
            return plan
        missing = [t["name"] for t in plan["titles"] if t["status"] == "missing"]
        if not missing:
            return {"ok": True, "message": "nothing missing", "queued": 0}

        batch = Batch(id=uuid.uuid4().hex[:12], platform=platform,
                      dat=plan["dat"], status=BATCH_PENDING,
                      queue=missing, per_pass=max(1, int(per_pass)))
        self.store.put_item("batches", batch.to_dict())
        self.store.save()
        return {"ok": True, "queued": len(missing), **batch.progress()}

    def collection_step(self, batch_id: str) -> dict:
        """Request the next slice. Deliberately one slice per call.

        Indexers and download clients are shared with whatever else the
        operator runs, and a 3,000-title set is not more important than their
        other traffic. Draining the queue in one pass would also mean losing
        the lot if the process stopped halfway.
        """
        with self._collection_batch_lock:
            return self._collection_step(batch_id)

    def _collection_step(self, batch_id: str) -> dict:
        from .collections import BATCH_DONE, BATCH_PAUSED, BATCH_RUNNING

        batches = self._batches()
        batch = batches.get(batch_id)
        if batch is None:
            return {"error": "no such batch"}
        if batch.status == BATCH_PAUSED:
            return {"paused": True, **batch.progress()}

        if not resolve(batch.platform or ""):
            guess = self._dat_platform(batch.dat)
            if guess:
                batch.platform = guess
        batch.status = BATCH_RUNNING
        # A set never pushes the queue past its cap. Before, every pass
        # grabbed its slice anyway and the cap evicted the oldest rows,
        # including downloads still running, which then finished in the client
        # with nothing left to import them. Now the set waits, and says so.
        room = self.store.queue_room
        if room <= 0:
            batch.waiting = (f"waiting for room in the Queue ({self.store.queue_active} of "
                             f"{self.store.queue_limit} downloads in progress)")
            self.store.put_item("batches", batch.to_dict())
            self.store.save()
            return {**batch.progress(), "waited": True}
        batch.waiting = ""
        for name in batch.take(min(batch.per_pass, room)):
            if not resolve(batch.platform or ""):
                batch.record(name, ok=False,
                             reason="this set has no platform; cancel it and "
                                    "request it again with a platform chosen")
                continue
            try:
                # The same once-only handoff RSS and the Wanted sweep use: a
                # title already queued, downloading or awaiting import review
                # (from any path, or another set) is not handed off again.
                result = self._automatic_request(name, batch.platform)
            except Exception as err:  # noqa: BLE001 - one title must not stop the set
                batch.record(name, ok=False,
                             reason=f"{err.__class__.__name__}: {err}")
                continue
            # `request` reports most failures in its result rather than
            # raising. Counting those as done showed a set as complete when
            # nothing had been grabbed.
            if isinstance(result, dict) and result.get("skipped"):
                # Already on its way. Counted as requested, never as failed.
                batch.record(name, ok=True)
                continue
            if isinstance(result, dict) and result.get("ok") is False:
                reason = str(result.get("error") or "request failed")
                if reason.startswith("no usable release"):
                    # `request` put the title on Wanted; say so, because
                    # "failed" alone reads as "dropped".
                    reason += " (kept on Wanted; the Wanted search retries it)"
                batch.record(name, ok=False, reason=reason)
            else:
                batch.record(name, ok=True)
        if not batch.queue:
            batch.status = BATCH_DONE
        self.store.put_item("batches", batch.to_dict())
        self.store.save()
        return batch.progress()

    #: Minutes between scheduled set passes when the setting is absent.
    COLLECTION_INTERVAL_MINUTES = 10

    def _collection_interval_minutes(self) -> int:
        """Minutes between scheduled set passes (setting, at least 1)."""
        try:
            value = int(self.store.settings.get("collection_batch_interval_minutes")
                        or self.COLLECTION_INTERVAL_MINUTES)
        except (TypeError, ValueError):
            value = self.COLLECTION_INTERVAL_MINUTES
        return max(1, value)

    def _collection_batches_active(self) -> bool:
        """Whether any queued set still has titles to request."""
        from .collections import BATCH_PENDING, BATCH_RUNNING
        return any(raw.get("queue") and raw.get("status") in (BATCH_PENDING, BATCH_RUNNING)
                   for raw in self.store.list_items("batches"))

    def collection_tick(self) -> dict:
        """One scheduled pass: the next slice of every set that is not paused."""
        from .collections import BATCH_PENDING, BATCH_RUNNING
        stepped, requested, failed, waiting = 0, 0, 0, 0
        for batch in list(self._batches().values()):
            if batch.status not in (BATCH_PENDING, BATCH_RUNNING) or not batch.queue:
                continue
            before_done, before_failed = len(batch.done), len(batch.failed)
            after = self.collection_step(batch.id)
            if after.get("error") or after.get("paused"):
                continue
            if after.get("waited"):
                waiting += 1
                continue
            stepped += 1
            requested += max(0, int(after.get("done", 0)) - before_done)
            failed += max(0, int(after.get("failed", 0)) - before_failed)
        if not stepped:
            if waiting:
                return {"stepped": 0, "waiting": waiting,
                        "message": f"{waiting} set(s) waiting for room in the Queue"}
            return {"stepped": 0, "message": "no collection set is queued"}
        return {"stepped": stepped, "requested": requested, "failed": failed,
                "message": f"{stepped} set(s): {requested} requested, {failed} failed"}

    def collection_control(self, batch_id: str, action: str) -> dict:
        with self._collection_batch_lock:
            return self._collection_control(batch_id, action)

    def _collection_control(self, batch_id: str, action: str) -> dict:
        from .collections import BATCH_PAUSED, BATCH_PENDING

        batches = self._batches()
        batch = batches.get(batch_id)
        if batch is None:
            return {"error": "no such batch"}
        if action == "pause":
            batch.status = BATCH_PAUSED
        elif action == "resume":
            batch.status = BATCH_PENDING
        elif action == "retry":
            batch.retry_failed()
        elif action == "cancel":
            self.store.delete_item("batches", batch_id)
            self.store.save()
            return {"ok": True, "cancelled": batch_id}
        else:
            return {"error": f"unknown action {action!r}"}
        self.store.put_item("batches", batch.to_dict())
        self.store.save()
        return batch.progress()

    def _loaded_dat_name(self, dat_name: str) -> tuple[str, str]:
        """The loaded DAT a set will use, as (name, error).

        `collection_plan` falls back to the first loaded DAT when the name is
        empty. A NAMED DAT that is not loaded must not take that fallback: the
        platform would be inferred from the requested name while the titles
        came from a different system's DAT.
        """
        names = self.dat_names()
        if dat_name:
            if dat_name in names:
                return dat_name, ""
            return "", (f"DAT {dat_name!r} is not loaded; pick one of the "
                        "loaded DATs")
        if not names:
            return "", ("no DAT loaded. Point DAT_PATH at a No-Intro or "
                        "Redump directory, or add one under Settings.")
        return names[0], ""

    def _require_verified_import(self, platform) -> bool:
        """Whether a completed download for `platform` must verify to import.

        Only on cartridge platforms (not arcade romsets), only when the
        operator has the gate on, and only when a DAT for that platform is
        actually loaded, because then the DAT is authoritative and a hash miss
        means the wrong bytes arrived (#505).
        """
        if platform is None or not bool(self.store.settings.get("import_require_verified", True)):
            return False
        if platform.is_disc or getattr(platform, "media", "") == "digital" \
                or getattr(platform, "archive_is_the_rom", False):
            return False
        return self._dat_entry_for(platform) is not None

    def _dat_entry_for(self, platform):
        """A name lookup over the DATs loaded for `platform`, or None (#506).

        `judge` uses it to accept a release whose title is an exact DAT entry
        even when the name carries another console as provenance, e.g.
        "... (Ninja JaJaMaru Retro Collection) (Switch)" in the NES DAT. The
        name set is built once per loaded index and platform.
        """
        slug = getattr(platform, "slug", "") or ""
        dats = getattr(self, "dats", None)
        if not slug or dats is None:
            return None
        catalog = self.store.settings.get("dat_catalog_platforms")
        mapping = tuple(sorted(catalog.items())) if isinstance(catalog, dict) else ()
        cache = getattr(self, "_dat_entry_cache", None)
        if cache is None or cache[0] is not dats or cache[2] != mapping:
            # One tuple assignment: a reader sees the old cache or the new one.
            cache = (dats, {}, mapping)
            self._dat_entry_cache = cache
        names = cache[1].get(slug)
        if names is None:
            from .collections import platform_for_dat
            # The snapshot the cache is tagged with, never the live setting:
            # a catalog edit mid-build must not mix two mappings.
            snapshot = dict(mapping) or None
            names = frozenset(
                name.casefold()
                for dat in getattr(dats, "dats", ())
                if platform_for_dat(dat.name, snapshot) == slug
                for name in dat.games)
            cache[1][slug] = names
        if not names:
            return None
        return lambda title: str(title or "").strip().casefold() in names

    def _dat_platform(self, dat_name: str) -> str:
        """The platform slug a DAT most likely covers, or "" (a UI default)."""
        from .collections import platform_for_dat
        catalog = self.store.settings.get("dat_catalog_platforms")
        return platform_for_dat(dat_name, catalog if isinstance(catalog, dict) else None)

    #: How many failure reasons each batch row carries to the page. Enough
    #: to see the pattern ("no usable release" forty times); the full list
    #: stays in the store for Retry failed.
    _BATCH_FAILURES_SHOWN = 20

    def collection_status(self) -> dict:
        dats = self.dat_names()
        return {"batches": [
                    {**b.progress(),
                     "failures": [{"title": name, "reason": reason}
                                  for name, reason in
                                  list(b.failed.items())[:self._BATCH_FAILURES_SHOWN]]}
                    for b in self._batches().values()],
                "dats": dats,
                "dat_platforms": {name: self._dat_platform(name) for name in dats},
                "interval_minutes": self._collection_interval_minutes()}

    def _is_source_torrent(self, client, row) -> bool:
        """Keep active DAT sources out of ordinary completion and import previews."""
        identity = str(row.get("hash") or row.get("id") or "").lower()
        return any(job.get("client_id") == getattr(client, "romarr_id", "")
                   and str(job.get("torrent_hash") or "").lower() == identity
                   and job.get("status") in ("running", "restore-needed")
                   for job in self.store.list_items("collection_sources"))

    def _source_client(self, client_id: str = ""):
        """Choose a supported client by its persisted identity."""
        clients = [c for c in self.clients
                   if isinstance(c, QBittorrent) or type(c) is Transmission]
        if client_id:
            return next((c for c in clients
                         if getattr(c, "romarr_id", "") == client_id), None)
        return clients[0] if len(clients) == 1 else None

    def _source_client_for_job(self, job):
        """Resolve a persisted job only against the Transmission endpoint that started it."""
        client = self._source_client(job.get("client_id", ""))
        endpoint = job.get("transmission_endpoint")
        if endpoint:
            try:
                if type(client) is not Transmission or client.endpoint_id() != endpoint:
                    return None
            except ValueError:
                return None
        return client

    def collection_source_torrents(self, include_all: bool = False) -> dict:
        """List existing torrent sources and persisted acquisition jobs.

        Torrent clients are usually shared with Radarr and Sonarr, so only
        torrents that look like game sets are offered unless `include_all`
        asks for everything. A torrent with an acquisition job is always kept.
        """
        from .source_filter import looks_like_game_torrent, torrent_labels

        rows, errors, hidden = [], [], 0
        jobs = self.store.list_items("collection_sources")
        job_hashes = {str(job.get("torrent_hash") or "").lower()
                      for job in jobs if isinstance(job, dict)}
        for client in self.clients:
            if not isinstance(client, QBittorrent) and type(client) is not Transmission:
                continue
            config = getattr(client, "_config", None)
            own = {DEFAULT_CATEGORY, str(getattr(config, "category", "") or "")}
            try:
                for torrent in client.torrents():
                    torrent_hash = str(torrent.get("hash") or "").lower()
                    is_game = (torrent_hash in job_hashes or looks_like_game_torrent(
                        str(torrent.get("name") or ""),
                        torrent_labels(torrent), own_categories=own))
                    if not (include_all or is_game):
                        hidden += 1
                        continue
                    rows.append({
                        "game": is_game,
                        "client_id": getattr(client, "romarr_id", ""),
                        "client_name": getattr(client, "romarr_name", client.name),
                        "hash": str(torrent.get("hash") or ""),
                        "name": str(torrent.get("name") or ""),
                        "size": int(torrent.get("size") or 0),
                        "state": str(torrent.get("state") or ""),
                        "category": str(torrent.get("category") or ""),
                    })
            except Exception as err:  # noqa: BLE001 - report client status to UI
                detail = ("authentication failed" if isinstance(err, QbitAuthenticationError)
                          else err.__class__.__name__)
                name = getattr(client, "romarr_name", client.name)
                log.warning("could not list collection torrents from %s: %s", name, detail)
                errors.append(f"{name}: {detail}")
        return {"torrents": rows, "errors": errors, "hidden": hidden,
                "jobs": jobs}

    def _collection_source_plan(self, client_id: str, torrent_hash: str,
                                dat_name: str, platform: str,
                                cap_bytes: int, **policy_kw) -> dict:
        """Match missing DAT titles against one existing source torrent."""
        from .collection_torrent import plan_source

        client = self._source_client(client_id)
        if client is None:
            return {"error": "select one configured torrent client"}
        try:
            torrent = next((t for t in client.torrents()
                            if str(t.get("hash") or "").lower()
                            == torrent_hash.lower()), None)
            if torrent is None:
                return {"error": "source torrent no longer exists"}
            listing = client.torrent_files(torrent_hash)
        except Exception as err:  # noqa: BLE001 - client failures are actionable
            detail = ("qBittorrent authentication failed"
                      if isinstance(err, QbitAuthenticationError) else err.__class__.__name__)
            return {"error": f"could not read the source torrent: {detail}"}
        plan = self.collection_plan(dat_name, platform, **policy_kw)
        if plan.get("error"):
            return plan
        dat = next((d for d in self.dats.dats if d.name == plan["dat"]), None)
        missing = [t["name"] for t in plan["titles"]
                   if t["status"] == "missing"]
        result = plan_source(missing, dat, listing, cap_bytes,
                             int(torrent.get("piece_size") or 0))
        if result.get("error"):
            return result
        result.update({
            "client_id": getattr(client, "romarr_id", ""),
            "client_name": getattr(client, "romarr_name", client.name),
            "torrent_hash": torrent_hash,
            "torrent_name": str(torrent.get("name") or ""),
            "dat": plan["dat"], "platform": platform,
        })
        return result

    def collection_source_start(self, client_id: str, torrent_hash: str,
                                dat_name: str, platform: str,
                                cap_bytes: int, **policy_kw) -> dict:
        """Serialize creation of a source acquisition job."""
        with self._collection_source_lock:
            if getattr(self, "_import_sweeps", 0):
                return {"error": "an import is running right now; try again in a moment"}
            return self._collection_source_start(client_id, torrent_hash,
                                                 dat_name, platform,
                                                 cap_bytes, **policy_kw)

    def _collection_source_start(self, client_id: str, torrent_hash: str,
                                 dat_name: str, platform: str,
                                 cap_bytes: int, **policy_kw) -> dict:
        """Persist the original source state before selecting a batch."""
        import shutil
        import uuid

        dat_name, dat_error = self._loaded_dat_name(str(dat_name or ""))
        if dat_error:
            return {"error": dat_error}
        platform = str(platform or "").strip() or self._dat_platform(dat_name)
        if not platform:
            return {"error": "select a platform before starting source acquisition"}
        selected_platform = resolve(platform)
        if selected_platform is None:
            return {"error": "select a valid platform before starting source acquisition"}
        platform = selected_platform.slug
        client = self._source_client(client_id)
        if client is None:
            return {"error": "select one configured torrent client"}
        client_key = getattr(client, "romarr_id", "")
        from .downloaders import active_torrent_queue_hash
        wanted = torrent_hash.lower()
        if any(q.download_client == client_key and q.state not in ("imported", "failed")
               and wanted in {active_torrent_queue_hash(q, client_key).lower(),
                              q.download_id.lower(),
                              q.release_id.removeprefix("btih:").lower(),
                              q.retained_torrent_hash.lower()} - {""}
               for q in self.queue):
            return {"error": "this torrent belongs to an active download request"}
        for existing in self.store.list_items("collection_sources"):
            if (existing.get("client_id") == client_key
                    and str(existing.get("torrent_hash") or "").lower() == torrent_hash.lower()
                    and existing.get("status") in {"running", "restore-needed"}):
                return {"error": "this torrent already has an active source job; finish or cancel it first"}
        plan = self._collection_source_plan(client_id, torrent_hash, dat_name,
                                            platform, cap_bytes, **policy_kw)
        if plan.get("error"):
            return plan
        if not plan["batches"]:
            return {"error": "no missing DAT files matched this torrent"}
        try:
            torrent = next(t for t in client.torrents()
                           if str(t.get("hash") or "").lower()
                           == torrent_hash.lower())
            if (torrent.get("category") == self.SOUNDTRACK_CATEGORY
                    or self.SOUNDTRACK_CATEGORY in (torrent.get("labels") or [])):
                return {"error": "soundtrack torrents cannot be used as DAT sources"}
            jobs = {"qbit-tag:" + tag.strip()
                    for tag in str(torrent.get("tags") or "").split(",") if tag.strip()}
            if any(q.download_client == client_key and q.state not in ("imported", "failed")
                   and q.download_id in jobs
                   for q in self.queue):
                return {"error": "this torrent belongs to an active download request"}
            raw_source_root = str(torrent.get("save_path") or torrent.get("content_path") or "")
            source_root = map_remote_path(
                raw_source_root,
                self._path_mappings_for(client, raw_source_root))
            if not source_root or not Path(source_root).is_dir():
                return {"error": "torrent source path is not mounted here"}
            stage_root = self.library / ".romarr-collection-spool"
            stage_root.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(stage_root).free
            if free < int(plan["cap_bytes"]):
                return {"error": "less free space than the selected staging cap"}
            listing = client.torrent_files(torrent_hash)
            original = {str(int(f.get("index"))): int(f.get("priority") or 0)
                        for f in listing if f.get("index") is not None}
            was_paused = str(torrent.get("state") or "").lower().startswith(("paused", "stopped"))
            job_id = uuid.uuid4().hex[:12]
            job = {
                "id": job_id, "client_id": getattr(client, "romarr_id", ""),
                "torrent_hash": torrent_hash, "torrent_name": plan["torrent_name"],
                "save_path": str(source_root), "platform": platform,
                "dat": plan["dat"], "cap_bytes": int(plan["cap_bytes"]),
                "reserve_bytes": int(plan["reserve_bytes"]),
                "original_priorities": original, "was_paused": was_paused,
                "source_files": {str(f["index"]): [f["name"], f["size"]] for f in listing},
                "original_native_priorities": ({str(f["index"]): f["native_priority"] for f in listing}
                                               if type(client) is Transmission else {}),
                "batches": plan["batches"], "batch": 0, "status": "running",
                "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "errors": [],
            }
            if type(client) is Transmission:
                job["transmission_endpoint"] = client.endpoint_id()
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            try:
                self._prepare_collection_source_batch(client, job, force=True)
            except Exception:
                self._finish_collection_source(client, job, "cancelled")
                raise
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            return {"ok": True, **self._source_job_progress(job)}
        except Exception as err:  # noqa: BLE001
            log.exception("could not start selective collection torrent")
            return {"error": f"could not start source torrent: {err.__class__.__name__}"}

    @staticmethod
    def _source_job_progress(job: dict) -> dict:
        """Summarize persisted source acquisition progress."""
        batches = job.get("batches") or []
        current = int(job.get("batch") or 0)
        total_titles = sum(len(b.get("groups") or []) for b in batches)
        done = sum(1 for b in batches for g in b.get("groups") or []
                   if g.get("status") == "imported")
        return {
            "id": job.get("id"), "torrent_name": job.get("torrent_name"),
            "dat": job.get("dat"), "platform": job.get("platform"),
            "status": job.get("status"), "batch": current + 1,
            "batches": len(batches), "done": done, "total": total_titles,
            "errors": job.get("errors") or [],
            "stage_path": job.get("stage_path") or "",
        }

    def _apply_source_priorities(self, client, job, updates, current):
        """Persist each possible intermediate state before changing priorities."""
        transition = [dict(current)]
        for update in updates:
            current = {**current, **{str(i): p for i, p in update.items()}}
            transition.append(current)
            job["priority_transition"] = list(transition)
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            if not client.set_file_priorities(job["torrent_hash"], update):
                raise RuntimeError("torrent client refused the source file priorities")

    def _prepare_collection_source_batch(self, client, job: dict, *,
                                        force: bool = False) -> bool:
        """Select one validated batch while preserving a recovery record."""
        batches = job.get("batches") or []
        index = int(job.get("batch") or 0)
        if index >= len(batches):
            return False
        files = client.torrent_files(job["torrent_hash"])
        self._check_source_selection(job, files)
        ids = {int(f["index"]) for f in files if f.get("index") is not None}
        priorities = {i: 0 for i in ids}
        wanted = {int(f["index"])
                  for group in batches[index].get("groups") or []
                  for f in group.get("files") or []}
        if not wanted or not wanted.issubset(ids):
            raise ValueError("planned source file list changed")
        expected = {i: (1 if i in wanted else 0) for i in ids}
        current = {int(f["index"]): int(f.get("priority") or 0)
                   for f in files if f.get("index") is not None}
        if not force and all(current.get(i) == p for i, p in expected.items()):
            if job.get("resume_pending"):
                job.pop("priority_transition", None)
                job.pop("selection_transition", None)
                self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
                if not client.resume_torrent(job["torrent_hash"]):
                    raise RuntimeError("torrent client refused to resume selected files")
                job.pop("resume_pending")
                self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            return True
        job["resume_pending"] = True
        self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
        if not client.pause_torrent(job["torrent_hash"]):
            raise RuntimeError("torrent client refused to pause before file selection")
        self._check_source_selection(job, client.torrent_files(job["torrent_hash"]))
        job["applied_priorities"] = {str(i): p for i, p in expected.items()}
        if type(client) is Transmission:
            job["applied_native_priorities"] = {
                str(f["index"]): 0 if int(f["index"]) in wanted else f["native_priority"]
                for f in files}
            job["selection_transition"] = [
                {"priorities": {str(i): p for i, p in current.items()},
                 "native_priorities": {str(f["index"]): f["native_priority"] for f in files}},
                {"priorities": job["applied_priorities"],
                 "native_priorities": job["applied_native_priorities"]}]
        if type(client) is Transmission:
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            if not client.set_file_priorities(job["torrent_hash"], expected):
                raise RuntimeError("Transmission refused the planned selection")
        else:
            self._apply_source_priorities(client, job, [priorities, {i: 1 for i in wanted}],
                                          {str(i): p for i, p in current.items()})
        verified_files = client.torrent_files(job["torrent_hash"])
        verified = {int(f["index"]): int(f.get("priority") or 0) for f in verified_files}
        if verified != expected:
            raise RuntimeError("torrent client did not apply the planned selection")
        if type(client) is Transmission and {
                str(f["index"]): f["native_priority"] for f in verified_files
                } != job["applied_native_priorities"]:
            raise RuntimeError("Transmission did not apply the planned native priorities")
        job.pop("priority_transition", None)
        job.pop("selection_transition", None)
        self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
        if not client.resume_torrent(job["torrent_hash"]):
            raise RuntimeError("torrent client refused to resume selected files")
        job.pop("resume_pending")
        self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
        return True

    def collection_source_step(self, job_id: str) -> dict:
        """Serialize source acquisition and restoration against other requests."""
        with self._collection_source_lock:
            return self._collection_source_step(job_id)

    def _collection_source_step(self, job_id: str) -> dict:
        """Stage and verify a ready batch, then advance or restore the source."""
        import shutil
        from pathlib import PurePosixPath

        job = deepcopy(self.store.get_item("collection_sources", job_id))
        if not job:
            return {"error": "no such source batch"}
        if job.get("status") != "running":
            return self._source_job_progress(job)
        client = self._source_client_for_job(job)
        if client is None:
            return {"error": "the torrent client for this batch is unavailable or its endpoint has changed"}
        batch_index = int(job.get("batch") or 0)
        batches = job.get("batches") or []
        if batch_index >= len(batches):
            self._finish_collection_source(client, job, "done")
            return self._source_job_progress(job)
        try:
            self._prepare_collection_source_batch(client, job)
            files = client.torrent_files(job["torrent_hash"])
            by_index = {int(f["index"]): f for f in files
                        if f.get("index") is not None}
            batch = batches[batch_index]
            waiting = []
            for group in batch.get("groups") or []:
                if group.get("status") == "imported":
                    continue
                for planned in group.get("files") or []:
                    row = by_index.get(int(planned["index"]))
                    if row is None or float(row.get("progress") or 0) < 1:
                        waiting.append(planned["name"])
            if waiting:
                return {"ok": True, "waiting": True,
                        "message": f"{len(waiting)} file(s) are still downloading",
                        **self._source_job_progress(job)}
            stage_root = self.library / ".romarr-collection-spool" / job_id
            stage_root.mkdir(parents=True, exist_ok=True)
            job["stage_path"] = str(stage_root)
            for group in batch.get("groups") or []:
                if group.get("status") == "imported":
                    continue
                game_dir = stage_root / str(group["id"])
                game_dir.mkdir(parents=True, exist_ok=True)
                for planned in group.get("files") or []:
                    rel = PurePosixPath(str(planned["name"]))
                    if rel.is_absolute() or ".." in rel.parts:
                        raise ValueError("torrent client returned an unsafe file path")
                    source = (Path(job["save_path"]) / Path(*rel.parts)).resolve(strict=True)
                    source.relative_to(Path(job["save_path"]).resolve())
                    dest = game_dir / Path(*rel.parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        if source.stat().st_size != int(planned["size"]):
                            raise ValueError(f"source size changed: {planned['name']}")
                        used = sum(p.stat().st_size for p in stage_root.rglob("*")
                                   if p.is_file())
                        if used + source.stat().st_size + int(job["reserve_bytes"]) > int(job["cap_bytes"]):
                            raise ValueError("staging cap would be exceeded")
                        shutil.copy2(source, dest)
                candidates = [p for p in game_dir.rglob("*") if p.is_file()]
                if not candidates:
                    raise ValueError(f"no staged file for {group['title']}")
                preferred = (".zip", ".7z", ".rar", ".chd", ".iso", ".cue",
                             ".gdi", ".m3u", ".cso", ".pbp")
                candidates.sort(key=lambda p: (preferred.index(p.suffix.lower())
                                               if p.suffix.lower() in preferred
                                               else len(preferred), p.name.lower()))
                result = self.adopt(str(candidates[0]), job["platform"],
                                    require_verified=True)
                if not result.get("ok"):
                    group["status"] = "failed"
                    group["error"] = "; ".join(
                        r.get("reason", "") for r in result.get("refused", []))
                    job["errors"] = [f"{group['title']}: {group['error']}"]
                    self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
                    return {"error": group["error"] or "verification/import failed",
                            **self._source_job_progress(job)}
                group["status"] = "imported"
                group["imported"] = result.get("imported") or []
                shutil.rmtree(game_dir, ignore_errors=True)
                self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            if batch_index + 1 < len(batches):
                job["batch"] = batch_index + 1
                self._prepare_collection_source_batch(client, job)
                self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            else:
                self._finish_collection_source(client, job, "done")
            return {"ok": True, **self._source_job_progress(job)}
        except Exception as err:  # noqa: BLE001 - persisted progress permits retry
            job["errors"] = [f"{err.__class__.__name__}: {err}"]
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            return {"error": job["errors"][0], **self._source_job_progress(job)}

    @staticmethod
    def _check_source_selection(job, files, *, restoring=False):
        """Refuse changed files or selections while allowing recorded recovery states."""
        identities = {str(f["index"]): [f["name"], f["size"]] for f in files}
        if job.get("source_files") and identities != job["source_files"]:
            raise ValueError("source file identity changed; review the torrent before retrying")
        current = {str(f["index"]): int(f.get("priority") or 0) for f in files}
        expected = job.get("applied_priorities", job.get("original_priorities"))
        batches = job.get("batches") or []
        batch = min(int(job.get("batch") or 0), len(batches) - 1)
        planned = [f for group in batches[batch].get("groups", []) for f in group.get("files", [])] if batches else []
        by_index = {str(f["index"]): f for f in files}
        for item in planned:
            actual = by_index.get(str(item["index"]))
            if (actual is None or ("name" in item and
                    (str(actual["name"]).replace(chr(92), "/") != item["name"]
                     or actual["size"] != item["size"]))):
                raise ValueError("planned source file identity changed; review before selecting")
        if "applied_priorities" not in job and not job.get("source_files") and planned:
            legacy = {i: (1 if i in {str(f["index"]) for f in planned} else 0) for i in current}
            if current == legacy:
                expected = legacy
        native = job.get("applied_native_priorities", job.get("original_native_priorities"))
        if native:
            current_native = {str(f["index"]): f.get("native_priority") for f in files}
            allowed = [{"priorities": expected, "native_priorities": native}]
            if restoring:
                allowed.append({"priorities": job.get("original_priorities"),
                                "native_priorities": job.get("original_native_priorities")})
            if restoring or job.get("resume_pending"):
                allowed.extend(job.get("selection_transition", []))
            if {"priorities": current, "native_priorities": current_native} not in allowed:
                raise ValueError("source selection changed outside this job; review before restoring")
        elif (expected is not None and current != expected
                and not (restoring and current == job.get("original_priorities"))
                and not ((restoring or job.get("resume_pending"))
                         and current in job.get("priority_transition", []))):
            raise ValueError("source selection changed outside this job; review before restoring")

    def _finish_collection_source(self, client, job: dict, status: str) -> None:
        """Persist restoration intent before touching the daemon."""
        job["status"], job["restore_status"] = "restore-needed", status
        self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
        if self._restore_source_priorities(client, job):
            job["status"] = job.pop("restore_status")
        self.store.put_item("collection_sources", deepcopy(job), require_persist=True)

    def _restore_source_priorities(self, client, job: dict) -> bool:
        """Restore saved priorities and pause state without overwriting external edits."""
        try:
            self._check_source_selection(job, client.torrent_files(job["torrent_hash"]), restoring=True)
            if not client.pause_torrent(job["torrent_hash"]):
                return False
            files = client.torrent_files(job["torrent_hash"])
            self._check_source_selection(job, files, restoring=True)
            original = {int(i): int(p) for i, p in
                        (job.get("original_priorities") or {}).items()}
            native = job.get("original_native_priorities") or {}
            if type(client) is Transmission:
                if not client.set_file_priorities(job["torrent_hash"], original,
                        native_priorities={int(i): int(p) for i, p in native.items()}):
                    return False
            else:
                updates = [{i: p for i, p in original.items() if p == priority}
                           for priority in sorted(set(original.values()))]
                current = {str(f["index"]): int(f.get("priority") or 0)
                           for f in files}
                self._apply_source_priorities(client, job, updates, current)
            files = client.torrent_files(job["torrent_hash"])
            if {int(f["index"]): int(f.get("priority") or 0) for f in files} != original:
                return False
            if native and {str(f["index"]): f.get("native_priority") for f in files} != native:
                return False
            job.pop("priority_transition", None)
            job.pop("selection_transition", None)
            job.pop("resume_pending", None)
            self.store.put_item("collection_sources", deepcopy(job), require_persist=True)
            if not job.get("was_paused") and not client.resume_torrent(job["torrent_hash"]):
                return False
            return True
        except Exception as err:  # noqa: BLE001
            job["errors"] = [f"could not restore source selection: {err}"]
            log.warning("could not restore source torrent priorities: %s",
                        err.__class__.__name__)
            return False

    def collection_source_control(self, job_id: str, action: str) -> dict:
        """Serialize source acquisition and restoration against other requests."""
        with self._collection_source_lock:
            return self._collection_source_control(job_id, action)

    def _collection_source_control(self, job_id: str, action: str) -> dict:
        """Cancel, restore or retry one persisted source job."""
        job = deepcopy(self.store.get_item("collection_sources", job_id))
        if not job:
            return {"error": "no such source batch"}
        if action in ("restore", "retry"):
            if action == "restore" and job.get("status") != "restore-needed":
                return {"error": "this batch is not waiting to be restored"}
            if action == "retry" and job.get("status") != "running":
                return {"error": "only a running source batch can be retried"}
            torrent = str(job.get("torrent_hash") or "").lower()
            if any(other.get("id") != job.get("id")
                   and other.get("client_id") == job.get("client_id")
                   and str(other.get("torrent_hash") or "").lower() == torrent
                   and other.get("status") in ("running", "restore-needed")
                   for other in self.store.list_items("collection_sources")):
                if action == "restore":
                    return {"error": "another batch now owns this torrent; "
                                     "restore it from that batch instead"}
                return {"error": "another batch owns this torrent"}
        if action == "cancel" and job.get("status") == "running":
            client = self._source_client_for_job(job)
            if client is None:
                return {"error": "the torrent client for this batch is unavailable or its endpoint has changed"}
            self._finish_collection_source(client, job, "cancelled")
        elif action == "restore":
            client = self._source_client_for_job(job)
            if client is None:
                return {"error": "the torrent client for this batch is unavailable or its endpoint has changed"}
            self._finish_collection_source(client, job, job.get("restore_status", "cancelled"))
        elif action == "retry":
            for batch in job.get("batches") or []:
                for group in batch.get("groups") or []:
                    if group.get("status") == "failed":
                        group.pop("error", None)
                        group["status"] = ""
            job["errors"] = []
            self.store.put_item("collection_sources", job, require_persist=True)
        else:
            return {"error": "unknown action"}
        return self._source_job_progress(job)

    def _prepare_metadata(self, providers: list[dict]) -> tuple[Metadata, list[dict]]:
        """Build a provider chain and a deep snapshot without publishing either."""
        return Metadata(deepcopy(providers)), deepcopy(providers)

    def reload_metadata(self) -> None:
        """Publish a complete Metadata chain, snapshot and revision together."""
        with self._metadata_lock:
            providers = self.store.list_items("metadata_providers")
            if (hasattr(self, "metadata")
                    and providers == getattr(self, "_metadata_provider_snapshot", None)):
                return
            metadata, snapshot = self._prepare_metadata(providers)
            revision = uuid.uuid4().hex
            self.metadata, self._metadata_provider_snapshot, self.metadata_revision = (
                metadata, snapshot, revision)

    def save_metadata_provider(self, cfg: dict) -> dict:
        """Validate a complete candidate before saving or publishing a provider."""
        with self._metadata_lock:
            providers = self.store.list_items("metadata_providers")
            candidate = dict(cfg)
            incoming_id = str(candidate.get("id") or "")
            if not incoming_id:
                # Mirror Store's short random identifier, before staging the
                # prospective chain, so saved and prepared rows are identical.
                existing_ids = {str(p.get("id")) for p in providers}
                while True:
                    incoming_id = uuid.uuid4().hex[:12]
                    if incoming_id not in existing_ids:
                        break
                candidate["id"] = incoming_id
            for index, existing in enumerate(providers):
                if str(existing.get("id")) == incoming_id:
                    providers[index] = candidate
                    break
            else:
                if cfg.get("id"):
                    raise ValueError("metadata provider no longer exists")
                providers.append(candidate)
            changed = providers != getattr(self, "_metadata_provider_snapshot", None)
            if changed:
                metadata, snapshot = self._prepare_metadata(providers)
                revision = uuid.uuid4().hex
            # Store.put_item also writes the settings file; no published chain
            # changes if preflight cannot build both candidate representations.
            saved = self.store.put_item("metadata_providers", candidate,
                                        require_persist=True)
            if changed:
                self.metadata, self._metadata_provider_snapshot, self.metadata_revision = (
                    metadata, snapshot, revision)
            return saved

    def delete_metadata_provider(self, provider_id: str) -> bool:
        """Publish a provider removal only after it has been saved."""
        with self._metadata_lock:
            providers = self.store.list_items("metadata_providers")
            remaining = [p for p in providers if str(p.get("id")) != provider_id]
            if len(remaining) == len(providers):
                return False
            metadata, snapshot = self._prepare_metadata(remaining)
            if not self.store.delete_item("metadata_providers", provider_id,
                                          require_persist=True):
                return False
            self.metadata, self._metadata_provider_snapshot, self.metadata_revision = (
                metadata, snapshot, uuid.uuid4().hex)
            return True

    def identify(self, filename: str = "", verification=None, platform: str = "") -> dict:
        """Name a game, and say how confidently.

        `matched_by` travels with the answer because "we matched a DAT name"
        and "we guessed from the filename" deserve different amounts of trust.
        A UI that shows a cover without saying which is inviting somebody to
        believe the wrong one.
        """
        with self._metadata_lock:
            metadata = self.metadata
        info = metadata.identify(verification=verification,
                                 filename=filename, platform=platform)
        return {
            "found": info.found,
            "title": info.title,
            "summary": info.summary,
            "released": info.released,
            "rating": info.rating,
            "genres": list(info.genres),
            "cover_url": info.cover_url,
            "source": info.source,
            "matched_by": info.matched_by,
            "developer": info.developer,
            "screenshot_url": info.screenshot_url,
            "marquee_url": info.marquee_url,
        }

    # --- media for folder libraries (#542) ---------------------------------

    def _scrape_library_cfg(self, library_id: str) -> dict:
        cfg = next((dict(c) for c, _ in self.game_libraries
                    if str(c.get("id") or "") == str(library_id or "")), None)
        if cfg is None:
            raise ValueError("no enabled library with that id")
        if str(cfg.get("type") or "").lower() not in ("folder", "retrobat"):
            raise ValueError("media scraping is for Folder and RetroBat libraries; "
                             "library servers scrape their own art")
        return cfg

    def _scrape_style(self, cfg: dict, override: str = "") -> str:
        style = str(override or "").strip().lower() or scrape_media.style_for(cfg)
        if not style:
            style = "legacy" if str(cfg.get("type") or "").lower() == "retrobat" else "es-de"
        if style not in scrape_media.STYLES:
            raise ValueError(f"style must be one of {', '.join(scrape_media.STYLES)}")
        return style

    def _scrape_rows(self, cfg: dict, platform: str = "") -> list[dict]:
        key = str(cfg.get("id") or "")
        return [row for row in self.frontend_rows(platform)
                if row.get("library_key") == key and row.get("path")]

    def _stored_identity(self, platform: str, *names: str) -> dict:
        for name in names:
            if name:
                identity = (self.store.game_meta(platform, name) or {}).get("identity") or {}
                if identity.get("title") or identity.get("cover_url"):
                    return identity
        return {}

    def _scrape_one(self, cfg: dict, rom: Path, identity: dict) -> None:
        """Save media for one imported ROM from an identity already fetched."""
        style = scrape_media.style_for(cfg)
        root = scrape_media.media_root(cfg, self.library_root(cfg))
        item = {"path": str(rom), "title": identity.get("title") or rom.stem}
        try:
            scrape_media.run([item], lambda _item: identity, style=style,
                             kinds=scrape_media.kinds_for(cfg), root=root, pause=0)
        except Exception:                          # noqa: BLE001 - enhancement only
            log.debug("media for %s could not be saved", rom, exc_info=True)

    def scrape_library_preview(self, library_id: str, *, platform: str = "",
                               style: str = "") -> dict:
        """What a scrape would fetch, read from disk only: no provider quota."""
        cfg = self._scrape_library_cfg(library_id)
        style = self._scrape_style(cfg, style)
        root = scrape_media.media_root(cfg, self.library_root(cfg))
        rows = self._scrape_rows(cfg, platform)
        items = scrape_media.plan(rows, style, scrape_media.kinds_for(cfg), root=root)
        with self._metadata_lock:
            metadata = self.metadata
        return {"library": cfg.get("name") or library_id, "style": style,
                "style_label": scrape_media.STYLES[style],
                "kinds": list(scrape_media.kinds_for(cfg)),
                "media_root": str(root) if style == "es-de" else "",
                "games": len(rows), "missing": len(items),
                "can_identify": bool(metadata is not None and metadata.can_identify()),
                "limit": scrape_media.DEFAULT_LIMIT, "items": items[:200]}

    def scrape_library_start(self, library_id: str, *, platform: str = "",
                             style: str = "", limit: int = 0) -> dict:
        """Fetch media for the games a preview lists, in the background.

        One run at a time, one provider lookup at a time, at most `limit`
        games per run, stopping when ScreenScraper says the quota is spent.
        A game already identified (at import, by hash) costs no lookup.
        """
        cfg = self._scrape_library_cfg(library_id)
        style = self._scrape_style(cfg, style)
        limit = max(1, min(int(limit or scrape_media.DEFAULT_LIMIT), 2000))
        root = scrape_media.media_root(cfg, self.library_root(cfg))
        kinds = scrape_media.kinds_for(cfg)
        items = scrape_media.plan(self._scrape_rows(cfg, platform), style, kinds,
                                  root=root)[:limit]
        with self._metadata_lock:
            metadata = self.metadata
        with self._lock:
            current = getattr(self, "_scrape_run", None)
            if current is not None and current.state == "running":
                raise RuntimeError("a media scrape is already running")
            state = self._scrape_run = scrape_media.Run(
                library=str(cfg.get("name") or library_id), style=style)
            state.total = len(items)

        def identify(item: dict) -> dict:
            # The quota check after each game reads this game's lookup only.
            retro_metadata.reset_screenscraper_status()
            rom = Path(item["path"])
            stored = self._stored_identity(item.get("platform") or "", rom.stem,
                                           str(item.get("title") or ""))
            if stored:
                return stored
            if metadata is None or not metadata.can_identify():
                return {}
            info = metadata.identify(filename=rom.name, platform=item.get("platform") or "")
            if not info.found:
                return {}
            identity = _identity_row(info)
            self.store.set_game_identity(item.get("platform") or "", rom.stem, identity)
            return identity

        def job():
            try:
                scrape_media.run(items, identify, style=style, kinds=kinds, root=root,
                                 run_state=state,
                                 quota_spent=lambda: retro_metadata.screenscraper_status()
                                 == retro_metadata.QUOTA)
            except Exception as exc:               # noqa: BLE001 - reported, not raised
                state.state, state.detail = "failed", str(exc)
                state.finished = time.time()
                log.warning("media scrape failed", exc_info=True)

        threading.Thread(target=job, name="romarr-scrape-media", daemon=True).start()
        return state.as_dict()

    def scrape_library_status(self) -> dict:
        state = getattr(self, "_scrape_run", None)
        return state.as_dict() if state is not None else {"state": "idle"}

    def frontend_rows(self, platform: str = "") -> list[dict]:
        """Export the full cached library with filenames supplied by its backend."""
        games = self._library_cache[0] or ()
        wanted = platform.strip().lower()
        sources = {cfg.get("name") or getattr(backend, "name", "library"): cfg
                   for cfg, backend in self.game_libraries}
        default = next(iter(sources.values()), {}) if len(sources) == 1 else {}
        directories = {}
        extensions = rom_file_extensions()
        rows = []
        for game in games:
            slug = (game.platform_slug or game.platform).lower()
            if wanted and wanted != slug:
                continue
            if game.origin == "cloud" or not game.file_name:
                continue
            if os.path.splitext(game.file_name)[1].lower() not in extensions:
                continue
            if not game.local_path and (not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug)
                    or any(char in game.file_name for char in ("/", chr(92), ":", chr(0)))
                    or game.file_name in (".", "..")):
                continue
            key = (game.source, slug)
            cfg = sources.get(game.source, default)
            if key not in directories:
                directories[key] = platform_dir(
                    self.library_root(cfg), slug, layout=self.library_layout(cfg),
                    platform_folders=self.platform_folders(cfg)) if slug else self.library_root(cfg)
            path = game.local_path or str(directories[key] / game.file_name)
            row = {"id": game.id, "title": game.name, "platform": slug,
                   "library_key": str(cfg.get("id") or game.source or "local"),
                   "filename": game.file_name, "path": path,
                   "region": ", ".join(game.regions)}
            # What a provider said about the game travels into an exported
            # gamelist.xml too (#542): description, date, developer, genre.
            identity = self._stored_identity(slug, Path(game.file_name).stem, game.name)
            row.update(scrape_media.gamelist_fields(identity))
            row.pop("name", None)
            rows.append(row)
        return rows

    def metrics(self) -> str:
        """Everything a scrape needs, from state already computed."""
        up = int(time.monotonic() - self._started)
        return render_metrics({
            "platforms": len(PLATFORMS),
            "queued": len(self.queue),
            "wanted": len(self.store.missing()),
            "blocklist": len(self.store.list_items("blocklist")),
            "uptime_seconds": up,
            "dependencies": {
                "prowlarr": bool(self.prowlarr._config.api_key),
                **{lib["name"]: bool(lib.get("ok"))
                   for lib in self.libraries_status()},
            },
            "imports": self.store.settings.get("_import_verdicts") or {},
        })

    def play_route_counts(self) -> dict:
        """How many supported platforms are playable, and by which route.

        On the status page because the answer changes with the operator's own
        setup -- configuring a stream server moves five platforms out of
        `download_only` -- and because an install where that number is
        surprising is one where something is misconfigured.
        """
        counts: dict[str, int] = {}
        by_player: dict[str, int] = {}
        download_only = 0
        for platform in PLATFORMS:
            routes = routes_for(platform, stream=self.stream,
                                players=self.players)
            if not routes.plays_without_downloading:
                download_only += 1
            for kind in set(routes.kinds):
                if kind != DOWNLOAD:
                    counts[kind] = counts.get(kind, 0) + 1
            # Counted per platform rather than per route so a platform two
            # players can open is one for each and not two of anything.
            for player in set(routes.players):
                by_player[player] = by_player.get(player, 0) + 1
        counts["download_only"] = download_only
        counts["total"] = len(PLATFORMS)
        counts["players"] = by_player
        return counts

    def retroarch_nci_status(self) -> dict:
        """The real-RetroArch source, or an honest account of there not being one.

        Its own row rather than folded into the stream server's, because the
        two answer different questions: `STREAM_SERVER_URL` is a custom HTTP
        router that knows its installed cores, while the NCI is stock
        RetroArch's UDP interface that knows only what is loaded right now.
        Host and port are shown -- never a credential, and the NCI has none,
        which is precisely why ROMarr sends it reads only.
        """
        if not self.retroarch_nci:
            return {
                "configured": False,
                "hint": ("set RETROARCH_NCI_HOST to a RetroArch running with "
                         "network_cmd_enable to see it here"),
            }
        return self.retroarch_nci.status()

    def moonlight_status(self) -> dict:
        """The Moonlight host, or an honest account of there not being one.

        Not folded into the stream-server row, because the two answer
        different questions and conflating them would hide the interesting
        one. A stream server that is down is broken. A Moonlight host that is
        up but whose app list ROMarr cannot read is *working perfectly* and
        still grants nothing -- and an operator needs to be told which of
        those they are looking at.
        """
        if not self.moonlight:
            return {
                "configured": False,
                "hint": ("set MOONLIGHT_HOST to a Wolf, Sunshine or Steam "
                         "Headless machine to see it here"),
                "kinds": list(MOONLIGHT_KINDS),
                "manual": PAIRING_IS_MANUAL,
            }
        return self.moonlight.status()

    def moonlight_pin(self, body: dict) -> dict:
        """Relay a PIN a human read off their own Moonlight client.

        The PIN never originates here and cannot: it is generated by the
        client, on the user's device, and both host implementations wait on a
        human to supply it. This endpoint exists so that the human types it
        into ROMarr instead of hunting for Wolf's PIN page in container logs
        or finding Sunshine's admin panel -- it saves a search, not a step.
        """
        if not self.moonlight:
            return {"ok": False, "detail": "no Moonlight host is configured"}
        return self.moonlight.submit_pin(
            str(body.get("pin") or ""),
            pair_secret=str(body.get("pair_secret") or ""),
            name=str(body.get("name") or "ROMarr"))

    def platform_directory(self) -> list[dict]:
        """Every platform with how it plays, for the API and the UI."""
        out = []
        for platform in PLATFORMS:
            routes = routes_for(platform, stream=self.stream,
                                players=self.players)
            out.append({
                "slug": platform.slug,
                "name": platform.name,
                "media": platform.media,
                # Games here ship as base game, update and DLC packages.
                "parts": platform.slug in PACKAGE_PLATFORMS,
                "extensions": list(platform.extensions),
                "max_size_mb": platform.max_size // (1024 * 1024),
                "play_routes": list(routes.kinds),
                "players": list(routes.players),
                "plays": routes.plays_without_downloading,
                "how": routes.summary(),
            })
        return out

    def player_directory(self) -> dict:
        """Every browser player, on or off, with what it will and will not run.

        Served whole rather than filtered to the enabled ones. The disabled
        entries are the useful ones: an operator looking at a library of Flash
        that will not play needs to see Ruffle listed and switched off, not an
        absence.
        """
        return {
            "players": self.players.as_dict(),
            "order": list(self.players.order),
            "setting": "ROMARR_PLAYERS",
            "known": sorted(PLAYERS),
            # What each one can reach across the shelf ROMarr has walked. A
            # capability with no number next to it is a claim; this is the
            # measurement.
            "library": (getattr(self, "_library_facets", None)
                        or {}).get("players", {}),
        }

    def play_for(self, name: str, platform: str = "",
                 present: bool | None = None) -> dict:
        """How one file plays: every route, every player, and every refusal.

        `name` may be a filename or a bare extension, because both arrive --
        RomM reports `fs_extension` without a dot and a person pastes a
        filename. `present` defaults to True; pass False for a row the library
        server holds without the bytes, which is the majority of a large
        catalogued library and the case with the most misleading default.
        """
        routes = routes_for_file(name, platform,
                                 present=True if present is None else present,
                                 stream=self.stream, players=self.players)
        return {
            "file": name,
            "platform": routes.platform,
            "present": True if present is None else bool(present),
            "plays": routes.plays_without_downloading,
            "absent": routes.absent,
            "routes": [{"kind": r.kind, "player": r.player, "detail": r.detail}
                       for r in routes.routes],
            "alternatives": [{"kind": r.kind, "player": r.player,
                              "detail": r.detail}
                             for r in routes.alternatives],
            "how": routes.summary(),
            "stream_unreachable": routes.stream_unreachable,
        }

    # How often the background reader checks each library for changes.
    COUNT_TTL = 300
    # A library whose change check never moves is still read in full this
    # often, for edits the check cannot see (deep folders, Gaseous metadata).
    FULL_REFRESH_TTL = 6 * 3600
    # How many rows each backend request fetches during the background walk.
    LIBRARY_PAGE = 1000
    # The ceiling on rows held in memory. A row is a name, a slug and a
    # cover URL -- ~200 bytes -- so a quarter million is ~50MB, which a
    # 512MB install carries comfortably. This replaced a 200-row page that
    # made big libraries render as "about the first 100 games".
    LIBRARY_MAX = 250_000

    def _player_tally(self, snapshot: list) -> dict:
        """How many rows each browser player can actually open, right now.

        The number the whole players model exists to produce, and the reason
        it is computed here rather than on request: it is one pass over the
        same 166k rows the facets are already walking, and answering it per
        page view would be a second pass per view.

        Memoised on (platform, extension, present) because a library of
        166,548 rows has fewer than three hundred distinct combinations of
        those, and `routes_for_file` is pure. Without it this loop is seconds;
        with it, it is noise.

        The stream server is deliberately not consulted. This counts *browser
        players*, and folding a stream route in would make a number about what
        a browser can do depend on whether a LAN service answered.
        """
        from collections import Counter

        counts: Counter = Counter()
        seen: dict[tuple, tuple] = {}
        absent = playable = 0
        for game in snapshot:
            # The slug, not the display name. See `Game.platform_slug` for
            # the three platforms where the difference is a wrong answer
            # rather than a cosmetic one.
            key = (str(game.platform_slug or game.platform or ""),
                   str(game.extension or ""),
                   (game.origin or "local") != "cloud")
            answer = seen.get(key)
            if answer is None:
                got = routes_for_file(key[1], key[0], present=key[2],
                                      players=self.players)
                answer = (tuple(sorted(set(got.players))),
                          bool(got.absent),
                          got.plays_without_downloading)
                seen[key] = answer
            players, is_absent, plays = answer
            for player in players:
                counts[player] += 1
            absent += is_absent
            playable += plays
        return {
            "by_player": dict(counts),
            # Named rather than derived, because "94,428 of these have no file
            # here" is the single most useful sentence about this library and
            # it must not be something a reader has to subtract to find.
            "no_file": absent,
            "plays_in_browser": playable,
            "rows": len(snapshot),
        }

    def _publish_if_current(self, generation: int, shelf: list, error: str, *,
                            partial: bool) -> None:
        """Publish a refresh pass only if the library configuration is unchanged."""
        if generation != getattr(self, "_library_generation", 0):
            log.info("library refresh finished for a configuration that has since changed; not published")
            return
        cached, at, _ = self._library_cache
        if partial and cached is not None and not getattr(self, "_library_partial", True):
            # Keep the completed catalogue readable while another pass is
            # traversing its sources, or when the new pass ends incomplete.
            if error:
                self._library_cache = (cached, at, error)
            return
        self._publish_library(shelf, error, partial=partial)

    def _publish_library(self, shelf: list, error: str, *,
                         partial: bool) -> None:
        """Swap the served library snapshot, sorted the way a shelf reads.

        Platform first, then title, the way RomM and every folder frontend
        lay a library out. Sorted here once per publish rather than per
        request, because sorting 166k rows on every page view is a page
        that saccades.
        """
        from collections import Counter

        snapshot = sorted(shelf, key=lambda g: (str(g.platform).lower(),
                                                str(g.name).lower()))
        platforms = Counter(str(g.platform) or "unknown" for g in snapshot)
        # The same tally split the way the headline is split. A platform chip
        # reading "Browser 94,415" invited exactly the wrong conclusion --
        # every one of those is a row for something that is not here, and the
        # chip looked identical to "Nintendo DS 8,112", which is 8,112 files
        # on a disk. The split comes from the walked rows rather than the
        # server because no library server offers a per-platform breakdown of
        # it; that makes it a prefix while the walk runs, which is why
        # `cached` travels alongside and the UI says so.
        on_disk = Counter(str(g.platform) or "unknown" for g in snapshot
                          if (g.origin or "local") != "cloud")
        cached_platforms = [
            {"platform": name, "count": count,
             "on_disk": on_disk.get(name, 0),
             "catalogued": count - on_disk.get(name, 0)}
            for name, count in sorted(platforms.items(),
                                      key=lambda kv: (-kv[1], kv[0]))]
        # Prefer the server's own list: it is complete from the first
        # second, where the cached one grows a platform at a time and hides
        # everything the walk has not reached yet. `cached` rides along so
        # the UI can show how much of each platform is browsable now.
        authoritative = getattr(self, "_server_platforms", None)
        if authoritative:
            have = {p["platform"]: p for p in cached_platforms}
            self._library_platforms = [
                {**row,
                 "cached": have.get(row["platform"], {}).get("count", 0),
                 "on_disk": have.get(row["platform"], {}).get("on_disk", 0),
                 "catalogued": have.get(row["platform"], {}).get("catalogued", 0)}
                for row in authoritative]
        else:
            self._library_platforms = [{**p, "cached": p["count"]}
                                       for p in cached_platforms]

        # Every other axis worth cutting a 166k-game shelf on, counted once
        # per publish rather than per request. Genre and year only exist for
        # games the library server has identified, so `identified` travels
        # with them -- a genre list covering 8% of the shelf has to say so,
        # or it reads as "you own almost nothing".
        genres, regions, decades = Counter(), Counter(), Counter()
        franchises, companies = Counter(), Counter()
        # How much of the shelf a calendar can actually place. Counted here
        # with everything else so the Calendar page can state its own
        # coverage without a second pass over 166k rows.
        released = 0
        identified = 0
        for game in snapshot:
            if game.genres or game.year:
                identified += 1
            for genre in game.genres:
                genres[genre] += 1
            for region in game.regions:
                regions[region] += 1
            for franchise in game.franchises:
                franchises[franchise] += 1
            for company in game.companies:
                companies[company] += 1
            if game.released:
                released += 1
            if game.year:
                decades[f"{(game.year // 10) * 10}s"] += 1
        rank = lambda counter, limit: [        # noqa: E731
            {"value": name, "count": count}
            for name, count in sorted(counter.items(),
                                      key=lambda kv: (-kv[1], kv[0]))[:limit]]
        self._library_facets = {
            "genres": rank(genres, 40),
            "regions": rank(regions, 20),
            "franchises": rank(franchises, 40),
            "companies": rank(companies, 40),
            "released": released,
            "decades": sorted(
                ({"value": name, "count": count}
                 for name, count in decades.items()),
                key=lambda d: d["value"]),
            "origins": rank(Counter(g.origin or "local" for g in snapshot), 5),
            # One level finer than `origins`, and the answer to the question
            # that started this: a catalogued half of 94,428 is not one thing.
            # Ranked rather than capped at the four known values so a backend
            # that learns a fifth catalogue shows up here without a change.
            "sources": rank(
                Counter(g.provenance or "local" for g in snapshot), 8),
            "identified": identified,
            "players": self._player_tally(snapshot),
        }
        # Kept separately from the facet: the facet is a filter menu and gets
        # truncated, where this is a headline the Library and Stats pages both
        # read and must always be complete.
        self._library_sources = dict(
            Counter(g.provenance or "local" for g in snapshot))
        self._library_partial = partial
        self._library_cache = (snapshot, time.monotonic(), error)

    def counts(self) -> dict:
        """Badge numbers for the nav rail.

        This never calls RomM. Caching a slow call still means somebody pays
        for it whenever the cache expires, and on a large library RomM's
        /api/roms can exceed two minutes -- so the page stalled for whoever
        happened to poll first.
        """
        games = self._count_cache[0]
        split = self.library_split()
        with self._lock:
            queued = sum(1 for i in self.queue if i.state in ("queued", "grabbed", "import-review"))
        # `games` stays the sum, because that is what the badge has always
        # meant and a nav badge that changed number overnight would read as
        # data loss. The two categories ride alongside it so the badge can
        # say which half is which instead of implying they are the same kind
        # of thing.
        return {"switch_gaps": self.switch_updates(cached_only=True).get("games_with_gaps", 0) if hasattr(self, "_switch_lock") else 0,
                "games": games,
                "games_on_disk": split["on_disk"],
                "games_catalogued": split["catalogued"],
                "missing": len(self.store.wanted), "queued": queued}

    def library_split(self) -> dict:
        """On disk here, catalogued elsewhere, and the total of both.

        The backend's own answer is preferred: it comes from the library
        server's database and is exact from the first refresh, where the
        walked shelf is a prefix of the truth for the minutes a large library
        takes to read. The shelf is the fallback for a backend that cannot
        split -- and when neither can answer, all three are None, which every
        surface renders as a dash rather than as zero.

        The three always come from the same place, and `counted_from` says
        which. Mixing them was tried and is wrong: a server total beside a
        cache-derived split gives three numbers that do not add up, and two
        of them move while the walk runs. Three consistent numbers that are
        only a prefix beat three authoritative-looking ones that disagree.
        """
        split = getattr(self, "_count_split", None) or {}
        total = split.get("total")
        if total is None:
            total = self._count_cache[0]
        on_disk, catalogued = split.get("on_disk"), split.get("catalogued")
        counted_from = "library server"
        if on_disk is None or catalogued is None:
            games, _, _ = self._library_cache
            if games:
                on_disk = sum(1 for g in games
                              if (g.origin or "local") != "cloud")
                catalogued = len(games) - on_disk
                total = len(games)
                counted_from = "cached rows"
            else:
                counted_from = ""
        return {"total": total, "on_disk": on_disk, "catalogued": catalogued,
                "counted_from": counted_from,
                "sources": dict(getattr(self, "_library_sources", {}) or {})}


    #: Shelves Discover builds out of the library you already have. This
    #: exists because the alternative -- RAWG or IGDB -- needs an API key
    #: nobody has on day one, so Discover was an empty page saying "add a
    #: provider". Your own library already knows its genres, ratings and
    #: years; browsing it is worth as much as browsing a storefront, and it
    #: works with nothing configured.
    LIBRARY_SHELVES = ("top-rated", "recent", "recently-added", "hidden-gems",
                       "by-genre", "by-franchise", "by-company", "multiplayer",
                       "anniversary")

    #: Which `Game` field each `by-*` shelf cuts on. One table rather than a
    #: branch each, because the shelves differ only in the field they read
    #: and the facet list they offer back.
    SHELF_FACETS = {"by-genre": "genres", "by-franchise": "franchises",
                    "by-company": "companies"}

    @staticmethod
    def _shelf_row(game) -> dict:
        """One game as Discover renders it.

        Everything here comes off the library server's own metadata. Nothing
        is looked up elsewhere and nothing is guessed, so a field that is
        empty means the server does not know it -- which is the normal case
        for most of a large, half-identified library.
        """
        return {"id": game.id, "title": game.name, "platform": game.platform,
                "cover_url": game.cover, "rating": game.rating,
                "year": game.year, "released": game.released,
                "added": game.added, "genres": list(game.genres),
                "franchises": list(game.franchises),
                "companies": list(game.companies[:3]),
                "modes": list(game.modes), "players": game.players,
                "origin": game.origin, "owned": True}

    def discover_library(self, shelf: str = "top-rated", genre: str = "",
                         value: str = "", limit: int = 40) -> dict:
        """Browse what you own, the way a storefront browses what it sells."""
        games, _, _ = self._library_cache
        if not games:
            return {"shelf": shelf, "items": [], "genres": [], "facet": [],
                    "error": "the library has not been read yet"}

        # `genre` is the older name for the same thing and still arrives from
        # bookmarked URLs; the shelves added since needed a name that was not
        # a lie for a company or a franchise.
        chosen = (value or genre or "").strip()
        rated = [g for g in games if g.rating > 0]
        facet_field = self.SHELF_FACETS.get(shelf, "")
        if shelf == "top-rated":
            rows = sorted(rated, key=lambda g: (-g.rating, g.name.lower()))
        elif shelf == "recent":
            rows = sorted((g for g in games if g.year),
                          key=lambda g: (-g.year, g.name.lower()))
        elif shelf == "recently-added":
            # What the library server took in most recently, which is a
            # different question from what came out most recently and the one
            # people actually ask after a scan finishes.
            rows = sorted((g for g in games if g.added),
                          key=lambda g: (g.added, g.name.lower()),
                          reverse=True)
        elif shelf == "hidden-gems":
            # Well-reviewed games on platforms you own few of -- the ones a
            # 166k-game shelf buries and a "top rated" list never surfaces.
            from collections import Counter
            per_platform = Counter(g.platform for g in games)
            rows = sorted(
                (g for g in rated if g.rating >= 7.5
                 and per_platform[g.platform] < 500),
                key=lambda g: (-g.rating, g.name.lower()))
        elif shelf == "multiplayer":
            # RomM records game modes, and "what can we play together" is the
            # question a shared library gets asked most.
            rows = sorted(
                (g for g in games
                 if any("player" in m.lower() or "co-op" in m.lower()
                        or "cooperative" in m.lower() or "multiplayer" in m.lower()
                        for m in g.modes)
                 and not (len(g.modes) == 1
                          and g.modes[0].lower() == "single player")),
                key=lambda g: (-g.rating, g.name.lower()))
        elif shelf == "anniversary":
            # Games that came out this day of the year, any year. The same
            # data the Calendar is built on, offered here because it is the
            # best "show me something I forgot I owned" there is.
            import datetime
            today = datetime.date.today().strftime("-%m-%d")
            rows = sorted((g for g in games if g.released.endswith(today)),
                          key=lambda g: (-g.rating, g.name.lower()))
        elif facet_field:
            low = chosen.lower()
            rows = sorted(
                (g for g in games
                 if any(x.lower() == low for x in getattr(g, facet_field))),
                key=lambda g: (-g.rating, g.name.lower())) if low else []
        else:
            return {"shelf": shelf, "items": [],
                    "error": f"unknown shelf; one of "
                             f"{', '.join(self.LIBRARY_SHELVES)}"}

        facets = getattr(self, "_library_facets", {})
        # The facet list belongs to the shelf being browsed: offering genres
        # while somebody browses franchises is a list of buttons that do
        # nothing. `genres` stays alongside it because the UI and anything
        # written against the older shape still read that key.
        facet_key = {"genres": "genres", "franchises": "franchises",
                     "companies": "companies"}.get(facet_field, "")
        return {
            "shelf": shelf,
            "genre": chosen,
            "value": chosen,
            "genres": [g["value"] for g in facets.get("genres", [])][:24],
            "facet": [g["value"] for g in facets.get(facet_key, [])][:40],
            "total": len(rows),
            "items": [self._shelf_row(g) for g in rows[:limit]],
        }

    #: What the Calendar can be pointed at. Each is a date the library server
    #: genuinely holds; there is deliberately no fifth view for "coming soon"
    #: sourced from anywhere else.
    CALENDAR_VIEWS = ("releases", "added", "updated", "upcoming")

    #: Which `Game` field each view reads. `releases` matches on month and day
    #: across every year -- an anniversary -- where the other two are real
    #: dates in a real month.
    CALENDAR_FIELDS = {"releases": "released", "added": "added",
                       "updated": "updated", "upcoming": "released"}

    def library_calendar(self, decade: str = "", view: str = "releases",
                         month: str = "", day: str = "",
                         limit: int = 200) -> dict:
        """A real calendar over the dates the library server actually holds.

        This used to be a bar chart of release years, and the Calendar page
        did not call it at all -- the page asked a metadata provider that
        needs an API key, so a fully-populated library rendered "add a
        metadata provider" forever. The dates were sitting in RomM the whole
        time.

        Three of them, and they answer different questions:

          * `releases` -- what came out on this day of the year, in any year.
            Anniversaries, because a ROM library is entirely back catalogue
            and "20 years ago today" is the only forward-looking thing it can
            honestly offer.
          * `added` -- when the library server took each file in.
          * `updated` -- when it last changed the row, which is when a
            metadata scan touched it.

        `upcoming` is the fourth and is usually empty on purpose. RomM has no
        concept of an unreleased game: every row is a file on disk or a
        catalogued entry for something that already shipped. If a row does
        carry a future release date this shows it, and if none do it says so
        rather than filling the page from somewhere else.
        """
        import calendar as calmod
        import datetime
        from collections import Counter

        games, _, _ = self._library_cache
        if not games:
            return {"years": [], "items": [], "days": [],
                    "error": "the library has not been read yet"}

        view = view if view in self.CALENDAR_VIEWS else "releases"
        field = self.CALENDAR_FIELDS[view]
        today = datetime.date.today()

        # One pass for the two things that have to be known before the month
        # can be chosen. Deliberately not a list comprehension building a
        # second 166k-element list per page view -- the shelf is already the
        # biggest thing in the process and this runs on every click.
        latest = ""
        dated = 0
        for game in games:
            stamp = getattr(game, field)
            if not stamp:
                continue
            dated += 1
            if stamp > latest:
                latest = stamp
        # Said out loud on every response. A calendar drawn over the
        # identified fraction of a library, presenting itself as the whole
        # library, is the quiet kind of lie this project exists to avoid:
        # somebody concludes their collection has no 1993 in it when really
        # nothing from 1993 was ever identified.
        coverage = {"dated": dated, "total": len(games), "field": field}

        # The month being browsed. Defaults to the one with something in it
        # rather than to today: a library imported in one batch has nothing
        # in the current month, and an empty grid reads as a broken page.
        if view == "releases":
            # Anniversaries ignore the year for matching, but the grid still
            # needs one to know how long the month is and which weekday it
            # starts on -- so it pages through the current year.
            head = f"{today.year:04d}-{today.month:02d}"
        else:
            head = latest[:7] or f"{today.year:04d}-{today.month:02d}"
        try:
            cursor = datetime.date.fromisoformat(
                f"{str(month or '').strip() or head}-01")
        except ValueError:
            cursor = datetime.date(today.year, today.month, 1)
        # Everything below matches against this rather than the caller's
        # string: a malformed ?month= falls back to a real month, and a
        # filter still reading the original would then match nothing and
        # render a working month as empty.
        month = f"{cursor.year:04d}-{cursor.month:02d}"
        first_weekday, length = calmod.monthrange(cursor.year, cursor.month)

        if view == "upcoming":
            horizon = today.isoformat()
            rows = sorted((g for g in games if g.released > horizon),
                          key=lambda g: (g.released, g.name.lower()))
            counts: Counter = Counter()
        else:
            # Matching by slice rather than by parsing a date: this walks the
            # whole shelf and a `date.fromisoformat` per row is the
            # difference between a page and a pause. `releases` compares only
            # the month segment because an anniversary is any year's.
            segment = f"{cursor.month:02d}" if view == "releases" else month
            span = slice(5, 7) if view == "releases" else slice(0, 7)
            # An undated row slices to "" and matches nothing, so it drops
            # out here rather than needing a filtered copy of the shelf.
            in_month = [g for g in games if getattr(g, field)[span] == segment]
            counts = Counter(int(getattr(g, field)[8:10] or 0)
                             for g in in_month)
            counts.pop(0, None)
            chosen = self._calendar_day(day, cursor, length, counts, today)
            rows = sorted((g for g in in_month
                           if getattr(g, field)[8:10] == f"{chosen:02d}"),
                          key=lambda g: (-g.rating, g.name.lower()))

        years = Counter(g.year for g in games if g.year)
        out = {
            "view": view,
            "views": list(self.CALENDAR_VIEWS),
            "today": today.isoformat(),
            "month": month,
            "month_name": calmod.month_name[cursor.month],
            # Monday-first, matching `calendar.monthrange`, so the UI can lay
            # a seven-column grid without recomputing the offset itself.
            "first_weekday": first_weekday,
            "days_in_month": length,
            "days": [{"day": n, "count": counts.get(n, 0)}
                     for n in range(1, length + 1)],
            "coverage": coverage,
            "decade": decade,
            "years": [{"year": y, "count": c} for y, c in sorted(years.items())],
            "decades": sorted({f"{(y // 10) * 10}s" for y in years}),
        }
        if view == "upcoming":
            out["day"] = ""
            out["items"] = [self._shelf_row(g) for g in rows[:limit]]
            if not rows:
                # Unchanged in substance now that a metadata provider can
                # answer the same question: this view is about the library,
                # the library has nothing unreleased in it, and the provider
                # shelf underneath is a different claim about different
                # games. Merging the two would be the easy lie -- a page that
                # looks like the operator has a release schedule when what
                # they have is somebody else's catalogue.
                out["note"] = ("RomM holds no unreleased titles. Every row in "
                               "a ROM library is a file, or a catalogue entry "
                               "for a game that already shipped, so there is "
                               "no release schedule to show -- and ROMarr "
                               "will not invent one. Anything under Elsewhere "
                               "came from a metadata provider's catalogue and "
                               "is owned by nobody here.")
            return out
        out["selected_day"] = chosen
        # An anniversary has no year, so it is not dressed up as a date. The
        # other two views are looking at one real month and say which.
        out["day"] = (f"{cursor.month:02d}-{chosen:02d}" if view == "releases"
                      else f"{month}-{chosen:02d}")
        if view == "releases":
            out["note"] = ("Anniversaries: what came out on this day, in any "
                           "year. Providers that only knew the year store it "
                           "as January 1st, so the first of each month is "
                           "heavier than the rest.")
        # `decade` keeps its original meaning: a decade beats the day grid,
        # because somebody who asked for the 1990s wants the 1990s.
        if decade:
            try:
                start = int(str(decade).rstrip("s"))
            except ValueError:
                start = 0
            if start:
                rows = sorted(
                    (g for g in games if g.year and start <= g.year < start + 10),
                    key=lambda g: (-g.year, -g.rating, g.name.lower()))
        out["items"] = [self._shelf_row(g) for g in rows[:limit]]
        return out

    @staticmethod
    def _calendar_day(day: str, cursor, length: int, counts, today) -> int:
        """Which square of the month to open, given what the caller asked for.

        Falls back to today, and to the busiest day in the month when today
        has nothing on it -- landing on an empty square is how a calendar
        with plenty in it looks empty. Measured against a real library that
        was not hypothetical: the Updated view opened on the 11th, which was
        blank, while the 4th of the same month held 11,155 rows.
        """
        wanted = str(day or "").strip()
        if wanted:
            # Accepts a bare day, an anniversary `MM-DD` and a full date, so
            # a link from any of the three views works in any of them.
            tail = wanted.split("-")[-1]
            if tail.isdigit() and 1 <= int(tail) <= length:
                return int(tail)
        if ((today.year, today.month) == (cursor.year, cursor.month)
                and counts.get(today.day)):
            return today.day
        if counts:
            return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        return today.day if (today.year, today.month) == (cursor.year,
                                                          cursor.month) else 1

    def peer_shelf(self, peer, offset: int = 0,
                   limit: int = SHELF_PAGE) -> tuple[list[dict], int]:
        """One page of the projection this peer may see, and the shelf's size."""
        rows = self._peer_projection(peer)
        return rows[offset:offset + limit], len(rows)

    def _peer_projection(self, peer) -> list[dict]:
        """The rows this peer may see, cached per library snapshot and policy.

        The policy is copied once and both the cache key and the filter are
        taken from the copy, so a policy write landing mid-build cannot file
        rows filtered under one scope under the key of another.
        """
        games, _, _ = self._library_cache
        games = games or []
        policy = replace(peer, platforms=tuple(peer.platforms),
                         libraries=tuple(peer.libraries))
        key = (self.federation.name, policy.scope, policy.platforms,
               policy.libraries, policy.access)
        cached = self._peer_projections.get(peer.peer_id)
        if cached is not None and cached[0] == key and cached[2] is games:
            return cached[1]
        rows, _ = self.federation.project_page(policy, games, limit=len(games))
        if policy.access == "fetch":
            for row in rows:
                row["fetchable"] = True
        # Keep only live peers on the current snapshot: a revoked peer or an
        # old library must not stay pinned in memory, and a build that was
        # in flight while its peer was revoked must not put it back.
        live = self.federation.peers
        kept = {pid: entry for pid, entry in self._peer_projections.items()
                if entry[2] is games and pid in live}
        if live.get(peer.peer_id) is peer:
            kept[peer.peer_id] = (key, rows, games)
        self._peer_projections = kept
        return rows

    def forget_peer_projection(self, peer_id: str) -> None:
        self._peer_projections = {pid: entry for pid, entry
                                  in self._peer_projections.items() if pid != peer_id}

    def _library_roots(self) -> list[Path]:
        """All configured local library roots, deduplicated and resolved."""
        roots: list[Path] = []
        seen: set[str] = set()
        candidates = [self.library] + [self.library_root(cfg) for cfg, _ in self.game_libraries]
        for root in candidates:
            if not root:
                continue
            try:
                resolved = Path(root).resolve()
            except OSError:
                continue
            key = str(resolved)
            if key not in seen and resolved.is_dir():
                seen.add(key)
                roots.append(resolved)
        return roots

    def peer_resolve_file(self, peer, title: str, platform: str = "",
                          sha1: str = "") -> tuple[Path | None, str, str]:
        """Resolve one local ROM file a confirmed `fetch` peer is allowed to download.

        Returns `(path, platform_slug, error)`. Never accepts a filesystem path
        from the peer and always verifies containment inside a library root.
        """
        if peer is None or not peer.confirmed:
            return None, "", "unknown or unconfirmed peer"
        if peer.access != "fetch":
            return None, "", "this server has not enabled 'Download from me' (fetch) for you"
        want_title = str(title or "").strip().casefold()
        want_platform = resolve(platform) if platform else None
        want_sha1 = str(sha1 or "").strip().lower()
        if not want_title:
            return None, "", "missing title"
        if platform and want_platform is None:
            return None, "", "unknown platform"
        if want_sha1 and not re.fullmatch(r"[0-9a-f]{40}", want_sha1):
            return None, "", "invalid SHA1"
        games, _, _ = self._library_cache
        error = ("that exact dump (SHA1) is not shared with you" if want_sha1
                 else "that game is not shared with you")
        for game in games or ():
            if not self._is_local(game) or game.name.strip().casefold() != want_title:
                continue
            slug = self._slug_of(game)
            if want_platform and slug != want_platform.slug:
                continue
            if not peer.may_see(game):
                continue
            found, _, error = self._peer_file_for_game(game, slug, want_sha1)
            if found is not None:
                return found, slug, ""
        return None, "", error

    def _peer_file_for_game(self, matched, plat_slug: str,
                            want_sha1: str) -> tuple[Path | None, str, str]:
        """Find a readable file belonging to a shared local library row."""
        from .dat import hash_file

        file_name = str(getattr(matched, "file_name", "") or "").strip()
        source = str(getattr(matched, "source", "") or "").strip()

        # Select only the owning library when the matched row names a source,
        # so two libraries sharing a filename can never serve the wrong file.
        lib_entries: list[tuple[Path, dict]] = []
        seen_roots: set[str] = set()
        if source:
            for cfg, backend in self.game_libraries:
                label = str(cfg.get("name") or getattr(backend, "name", "library") or "")
                if label != source:
                    continue
                root = self.library_root(cfg)
                if not root:
                    continue
                try:
                    resolved = Path(root).resolve()
                except OSError:
                    continue
                if resolved.is_dir() and str(resolved) not in seen_roots:
                    seen_roots.add(str(resolved))
                    lib_entries.append((resolved, cfg))
        if not lib_entries and not source:
            for cfg, _ in self.game_libraries:
                root = self.library_root(cfg)
                if not root:
                    continue
                try:
                    resolved = Path(root).resolve()
                except OSError:
                    continue
                if resolved.is_dir() and str(resolved) not in seen_roots:
                    seen_roots.add(str(resolved))
                    lib_entries.append((resolved, cfg))
            if self.library:
                try:
                    resolved = Path(self.library).resolve()
                    if resolved.is_dir() and str(resolved) not in seen_roots:
                        seen_roots.add(str(resolved))
                        lib_entries.append((resolved, {}))
                except OSError:
                    pass
        if not lib_entries:
            return None, plat_slug, "no readable local library folder on this server"

        def _safe_file(candidate: Path, root: Path) -> Path | None:
            try:
                if candidate.is_symlink() or not candidate.is_file():
                    return None
                resolved = candidate.resolve()
                if not resolved.is_relative_to(root):
                    return None
                if want_sha1 and hash_file(resolved)["sha1"] != want_sha1:
                    return None
                return resolved
            except OSError:
                return None

        def _plat_dirs(root: Path, cfg: dict) -> list[Path]:
            dirs: list[Path] = []
            if plat_slug:
                pdir = platform_dir(
                    root, plat_slug,
                    layout=self.library_layout(cfg),
                    platform_folders=self.platform_folders(cfg),
                )
                for d in (pdir, root / plat_slug, root / plat_slug / "roms", root):
                    if d not in dirs:
                        dirs.append(d)
            else:
                dirs.append(root)
            return dirs

        def _safe_dir(candidate: Path, root: Path) -> Path | None:
            # A game that is a folder (a PC game, a Switch title with its
            # update and DLC). A SHA1 names one file, so it cannot name one.
            try:
                if want_sha1 or candidate.is_symlink() or not candidate.is_dir():
                    return None
                resolved = candidate.resolve()
                return resolved if resolved.is_relative_to(root) and resolved != root else None
            except OSError:
                return None

        local_path = str(getattr(matched, "local_path", "") or "")
        if local_path:
            candidate = Path(local_path)
            for root, _ in lib_entries:
                full = candidate if candidate.is_absolute() else root / candidate
                found = _safe_file(full, root) or _safe_dir(full, root)
                if found is not None:
                    return found, plat_slug, ""
            return None, plat_slug, "the indexed file is unavailable or its SHA1 differs"

        # 1. Exact filename lookup under configured platform folders.
        if file_name:
            safe_rel = Path(file_name.replace(chr(92), "/")).name
            for root, cfg in lib_entries:
                search_dirs = _plat_dirs(root, cfg)
                for folder in search_dirs:
                    found = _safe_file(folder / safe_rel, root) or _safe_dir(folder / safe_rel, root)
                    if found is not None:
                        return found, plat_slug, ""
                # Subfolder match inside the configured platform directory
                if plat_slug and search_dirs and search_dirs[0].is_dir():
                    for child in search_dirs[0].rglob("*"):
                        if child.name != safe_rel:
                            continue
                        found = _safe_file(child, root)
                        if found is not None:
                            return found, plat_slug, ""

        # 2. Stem-based match inside the configured platform folder
        for root, cfg in lib_entries:
            search_dirs = _plat_dirs(root, cfg)
            for folder in search_dirs:
                if not folder.is_dir():
                    continue
                try:
                    for entry in folder.iterdir():
                        if matched.name.casefold() in (entry.stem.casefold(), entry.name.casefold()):
                            found = _safe_file(entry, root) or _safe_dir(entry, root)
                            if found is not None:
                                return found, plat_slug, ""
                except OSError:
                    continue
        return None, plat_slug, "file is not stored locally on disk on this friend's server"

    def peer_request(self, peer, title: str, platform: str) -> dict:
        """A peer asking me to acquire something.

        Allowed only for `fetch`; a `catalogue` peer sees the shelf and
        acquires through its OWN indexers, which is the safe default and
        the reason catalogue exists as a separate grant.
        """
        if peer.access != "fetch":
            return {"ok": False,
                    "error": "this peer may see the catalogue but not "
                             "request downloads"}
        return self.request(title, platform)

    #: How long a resolved game set is reused for the requests that fetch its
    #: files. Long enough for one transfer's many requests, short enough that
    #: a changed library or policy is seen within minutes.
    PEER_SET_TTL = 300.0

    def peer_resolve_set(self, peer, title: str, platform: str = "",
                         sha1: str = "") -> tuple[str, list, str, str]:
        """Every file of one shared game, as `(folder, members, slug, error)`.

        Built on `peer_resolve_file`, so the same scope, access and
        containment checks decide; then widened to the whole game with
        `peer_transfer.game_set` (a disc's tracks, a game folder). Cached per
        peer and policy, because a game of a thousand files is asked for a
        thousand times in one transfer.
        """
        from .peer_transfer import game_set

        key = (peer.peer_id, peer.access, peer.scope, tuple(peer.platforms),
               tuple(peer.libraries), str(title or "").strip().casefold(),
               str(platform or "").strip().casefold(), str(sha1 or "").strip().lower(),
               id(self._library_cache[0]))
        cache = self.__dict__.setdefault("_peer_sets", {})
        now = time.monotonic()
        hit = cache.get(key)
        if hit is not None and now - hit[0] < self.PEER_SET_TTL:
            return hit[1]
        path, slug, err = self.peer_resolve_file(peer, title, platform, sha1)
        if path is None:
            return "", [], "", err
        try:
            folder, members = game_set(path, self._containing_root(path))
        except (OSError, ValueError) as error:
            return "", [], "", str(error)
        result = (folder, members, slug, "")
        if len(cache) > 256:
            cache.clear()
        cache[key] = (now, result)
        return result

    def _containing_root(self, path: Path) -> Path:
        """The library root a resolved shared path lives under."""
        resolved = Path(path).resolve()
        for root in self._library_roots():
            if resolved.is_relative_to(root):
                return root
        raise ValueError("that game is outside the shared libraries")

    def peer_hashes(self):
        """The owner's SHA-256 cache for files friends copy."""
        from .peer_transfer import HashCache

        cache = self.__dict__.get("_peer_hash_cache")
        if cache is None:
            cache = self.__dict__.setdefault("_peer_hash_cache", HashCache())
        return cache

    def shared_emulators_dir(self) -> Path | None:
        """The emulators folder this server shares with friends allowed it."""
        from .peer_emulators import find_folder

        return find_folder(self._library_roots(),
                           str(self.store.settings.get("emulators_share_path") or ""))

    def peer_emulators(self, peer) -> tuple[list[dict], str]:
        """The emulator packages a friend may install, or why none."""
        from .peer_emulators import shared_entries

        if peer is None or not peer.confirmed:
            return [], "unknown or unconfirmed peer"
        if not peer.share_emulators:
            return [], "this server has not shared its emulators folder with you"
        folder = self.shared_emulators_dir()
        if folder is None:
            return [], "this server has no emulators folder to share"
        return shared_entries(folder), ""

    def peer_emulator_set(self, peer, entry: str) -> tuple[str, list, str]:
        """Every file of one shared emulator package, as `(folder, members, error)`."""
        from .peer_emulators import entry_path
        from .peer_transfer import game_set

        _, why = self.peer_emulators(peer)
        if why:
            return "", [], why
        folder = self.shared_emulators_dir()
        path = entry_path(folder, str(entry or ""))
        if path is None:
            return "", [], "that emulator is not shared with you"
        try:
            name, members = game_set(path, folder)
        except (OSError, ValueError) as error:
            return "", [], str(error)
        return name, members, ""

    def bios_folder(self) -> Path | None:
        """This ROMarr's BIOS folder: the one chosen in settings (a network
        share such as ``\\\\nas\\roms\\bios`` works), or `bios/` in or beside a library."""
        from .peer_emulators import find_folder

        return find_folder(self._library_roots(),
                           str(self.store.settings.get("bios_share_path") or ""), name="bios")

    def peer_bios_set(self, peer, name: str, platform: str = "") -> tuple[str, list, str]:
        """One BIOS file a friend allowed emulators may copy, as a one-file set."""
        from .peer_emulators import bios_file

        if peer is None or not peer.confirmed:
            return "", [], "unknown or unconfirmed peer"
        if not peer.share_emulators:
            return "", [], "this server has not shared its emulators and BIOS with you"
        path = bios_file(self.bios_folder(), name, platform)
        if path is None:
            return "", [], "that BIOS file is not on this server"
        return "", [(path.name, path.resolve())], ""

    # ------------------------------------------------- the outbound half --
    #
    # Everything above answers a peer. Everything below CALLS one. The two
    # halves use the same credential in opposite directions: the invitation
    # secret is stored as `token` on both sides, so no second exchange is
    # needed to talk back.

    def _disc_match_client(self, platform: str):
        """Reuse the operator's configured Compressatorium for disc verification."""
        from .compressatorium import DOLPHIN_PLATFORMS, CompressatoriumClient, CompressatoriumConfig
        from .compressatorium_plugin import connection

        if platform not in DOLPHIN_PLATFORMS:
            return None
        url, api_key, _ = connection(self._env)
        return CompressatoriumClient(CompressatoriumConfig(url, api_key)) if url else None

    def _import_hash_options(self) -> dict:
        """Check imported payloads against retained copies across all configured roots."""
        index = getattr(self, "hashes", None)
        if index is None or not self.store.settings.get("hash_index", True):
            return {}
        roots = [self.library]
        roots.extend(self.library_root(cfg) for cfg, _ in self.game_libraries)
        return {"hash_index": index, "duplicate_roots": tuple(dict.fromkeys(roots))}

    def _identify_after_import(self, verdict, platform: str, game: str,
                               destination=None, library_cfg: dict | None = None) -> None:
        """Name a verified import from its hashes, in the background (#247).

        The import has already verified the file against a DAT, so it holds
        the dump's CRC, MD5 and SHA-1; hash-aware providers (ScreenScraper)
        identify by those far more reliably than by a file name. Queued on one
        worker and never awaited: metadata must not slow, block or fail an
        import, and a provider that is down costs nothing but the metadata.
        """
        from .dat import VERIFIED
        if getattr(verdict, "status", "") != VERIFIED or not game:
            return
        with self._metadata_lock:
            metadata = self.metadata
        try:
            if metadata is None or not metadata.can_identify():
                return
        except Exception:                          # noqa: BLE001 - enhancement only
            return

        def job():
            try:
                info = metadata.identify(verification=verdict, platform=platform)
                if not info.found:
                    return
                identity = _identity_row(info)
                self.store.set_game_identity(platform, game, identity)
                # A folder library that scrapes media gets this game's art
                # now, from the answer just paid for (#542).
                if destination and scrape_media.style_for(library_cfg or {}):
                    self._scrape_one(library_cfg, Path(destination), identity)
            except Exception:                      # noqa: BLE001 - enhancement only
                log.debug("metadata for %s could not be fetched", game, exc_info=True)

        with self._lock:
            pool = getattr(self, "_identify_pool", None)
            if pool is None:
                pool = self._identify_pool = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="romarr-identify")
        try:
            pool.submit(job)
        except RuntimeError:                       # interpreter shutting down
            pass

    def _compress_after_import(self, destination, platform: str, game: str,
                               library_cfg: dict | None = None) -> None:
        """Queue an eligible Switch import after its library references are saved."""
        if (platform == "switch" and destination
                and self.store.settings.get("decompress_switch_imports") is True):
            # NSZ to NSP on import is the opposite of compressing it, so the
            # two settings never both run (the store refuses both on).
            if Path(destination).suffix.lower() in (".nsz", ".xcz"):
                try:
                    self._queue_nsz(Path(destination), "decompress")
                except (OSError, ValueError):
                    log.warning("nsz: could not queue %s", Path(destination).name, exc_info=True)
            return
        if platform != "switch" or not destination or self.store.settings.get("compress_switch_imports") is not True:
            return
        path = Path(destination)
        if not switch_compress.wants_compression(path):
            return
        if path.suffix.lower() == ".xci" and self.store.settings.get("compress_switch_xci") is not True:
            return
        compression = str(self.store.settings.get("nsz_compression")
                          or switch_compress.DEFAULT_COMPRESSION)
        from . import compressatorium_plugin
        url, api_key, _source = compressatorium_plugin.connection(self._env)
        source = str(path)
        endpoint = hashlib.sha256(url.rstrip("/").encode()).hexdigest()
        cfg = library_cfg or {}
        record = SwitchCompressionJob(
            source, platform, game, endpoint,
            library_root=str(self.library_root(cfg).resolve()), library_id=str(cfg.get("id") or ""))

        def track_job(job_id: str, previous_ids: tuple[str, ...]) -> None:
            self.store.track_switch_compression(replace(record, job_id=job_id, previous_ids=previous_ids))

        def job():
            try:
                try:
                    outcome = switch_compress.compress_import(
                        path, url=url, api_key=api_key, compression=compression, track_job=track_job)
                except Exception as exc:  # noqa: BLE001 - the import stays successful
                    log.warning("compress: could not process %s", path.name, exc_info=True)
                    tracked = self.store.switch_compression_job(source)
                    status = switch_compress.PENDING if tracked is not None else switch_compress.FAILED_STATUS
                    outcome = switch_compress.CompressOutcome(
                        source, status, error=f"unexpected error: {type(exc).__name__}")
                self._record_compress(outcome, record)
            except Exception:  # noqa: BLE001 - a tracked job is reconciled separately
                log.warning("compress: could not record %s", path.name, exc_info=True)
            finally:
                with self._lock:
                    self._active_switch_compression.discard(source)

        with self._lock:
            if (source in self._active_switch_compression
                    or self.store.switch_compression_job(source) is not None):
                return
            self._active_switch_compression.add(source)
            pool = getattr(self, "_compress_pool", None)
            if pool is None:
                pool = self._compress_pool = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="romarr-compress")
        try:
            pool.submit(job)
        except RuntimeError:  # interpreter shutting down
            with self._lock:
                self._active_switch_compression.discard(source)

    def _schedule_switch_reconciliation(self) -> str:
        """Keep polling and hashing large ROMs off the shared scheduler thread."""
        with self._lock:
            if self._switch_reconcile_thread is not None and self._switch_reconcile_thread.is_alive():
                return "Switch compression reconciliation is already running"
            self._switch_reconcile_thread = threading.Thread(
                target=self._reconcile_switch_compression, name="romarr-compress-reconcile", daemon=True)
            self._switch_reconcile_thread.start()
        return "Switch compression reconciliation started"

    def _reconcile_switch_compression(self) -> str:
        """Poll tracked jobs once, including submissions from a previous run."""
        from . import compressatorium, compressatorium_plugin
        url, api_key, _source = compressatorium_plugin.connection(self._env)
        endpoint = hashlib.sha256(url.rstrip("/").encode()).hexdigest()
        client = compressatorium.CompressatoriumClient(
            compressatorium.CompressatoriumConfig(base_url=url, api_key=api_key, timeout=5)) if url else None
        rows = self.store.pending_switch_compression()
        start = self._switch_reconcile_offset % len(rows) if rows else 0
        # Bound network work per scheduler tick, rotating past slow jobs.
        batch = (rows[start:] + rows[:start])[:4]
        self._switch_reconcile_offset = start + len(batch)
        settled = 0
        for row in batch:
            with self._lock:
                if (row.source in self._active_switch_compression
                        or self.store.switch_compression_job(row.source) != row):
                    continue
                self._active_switch_compression.add(row.source)
            try:
                service = client if row.endpoint == endpoint else None
                if service is not None and not row.job_id:
                    job_id = switch_compress.resolve_job_id(row.source, row.previous_ids, service)
                    if job_id:
                        row = replace(row, job_id=job_id)
                        self.store.track_switch_compression(row)
                outcome = switch_compress.reconcile_import(row.source, row.job_id, service)
                if outcome is not None:
                    self._record_compress(outcome, row)
                    settled += 1
            except Exception:  # noqa: BLE001 - leave this job for the next poll
                log.warning("compress: could not reconcile %s", Path(row.source).name, exc_info=True)
            finally:
                with self._lock:
                    self._active_switch_compression.discard(row.source)
        return f"Settled {settled} Switch compression job(s)"

    def _record_compress(self, outcome, job: SwitchCompressionJob) -> None:
        """Persist the compression result before asking the owning library to rescan."""
        target, label, output = None, "", ""
        if outcome.status == switch_compress.COMPRESSED:
            root = Path(job.library_root) if job.library_root else self.library
            output = outcome.output
            physical = ""
            try:
                with Path(output).open("rb") as file:
                    physical = hashlib.file_digest(file, lambda: hashlib.sha1(usedforsecurity=False)).hexdigest()
            except OSError:
                log.warning("compress: could not hash %s", Path(output).name, exc_info=True)
            self.hashes.move_paths({outcome.source: output}, root=root,
                                   physical_hashes={outcome.source: physical})
            target = next(((cfg, backend) for cfg, backend in self.game_libraries
                           if job.library_id and cfg.get("id") == job.library_id
                           and self.library_root(cfg).resolve() == root), None)
            if target is not None:
                label = target[0].get("name") or getattr(target[1], "name", "library")
        detail = outcome.describe()
        event = Event(kind="compress", game=job.game, platform=job.platform,
                      release=Path(outcome.source).name, library=label, detail=detail)
        if outcome.status == switch_compress.PENDING:
            self.store.record(event)
        elif not self.store.finish_switch_compression(
                event, outcome.source, output, job_id=outcome.job_id):
            return
        log.info("compress: %s", detail)
        if target is not None and self.store.settings.get("rescan_after_import", True):
            try:
                self._rescan_library(target[1], target[0], job.platform)
            except Exception:  # noqa: BLE001 - the outcome is already committed
                log.warning("compress: library rescan failed for %s", event.release, exc_info=True)

    def _index_hash(self, verdict, platform: str, fallback: str,
                    destination=None, *, sha1: str = "") -> None:
        """Record an imported file's hash, if verification produced one.

        Import is where new ROMs arrive, so without this the index only ever
        reflects the last audit and netplay would go stale the moment the
        acquisition pipeline did its job.
        """
        rom = getattr(verdict, "rom", None)
        physical_sha1 = str(sha1 or "")
        sha1 = str(getattr(rom, "sha1", "") or physical_sha1)
        if not sha1:
            return
        from .dat import VERIFIED
        path = ""
        if destination:
            try:
                routed = self.library_for(platform)
                root = self.library_root(routed[0]) if routed else self.library
                path = Path(destination).resolve().relative_to(
                    Path(root).resolve()).as_posix()
            except (OSError, ValueError):
                # Keep an unusable external path out of the library index.
                path = ""
        self.hashes.add(sha1, getattr(verdict, "game", "") or fallback,
                        platform, getattr(verdict, "status", "") == VERIFIED,
                        path, physical_sha1=physical_sha1)
        self.hashes.save()

    #: Progress of the background hash seed, so the UI can show it moving
    #: instead of holding a request open for twenty minutes.
    _seed_thread = None
    _seed_state: dict = {"status": "idle", "seen": 0, "added": 0}

    def seed_status(self) -> dict:
        state = dict(ROMarr._seed_state)
        state["total"] = len(self.hashes)
        state["running"] = bool(ROMarr._seed_thread
                                and ROMarr._seed_thread.is_alive())
        return state

    def start_hash_seed(self, *, quiet: bool = False) -> dict:
        """Seed hashes in the background.

        Reading 166,578 entries out of RomM in pages is minutes of HTTP. Doing
        it inside the request meant the page sat there loading, which is not a
        thing anybody should have to wait through -- and it is the reason this
        runs itself at startup rather than waiting to be asked.
        """
        import threading as _threading

        if ROMarr._seed_thread is not None and ROMarr._seed_thread.is_alive():
            return {"ok": True, "already": True, **self.seed_status(),
                    "detail": "Already reading your library."}

        ROMarr._seed_state = {"status": "running", "seen": 0, "added": 0,
                              "started": datetime.now(timezone.utc)
                              .isoformat(timespec="seconds")}

        def run():
            try:
                result = self.index_hashes_from_library(
                    progress=ROMarr._seed_state)
                ROMarr._seed_state.update(result, status="done")
            except Exception as err:                # noqa: BLE001 - reported
                log.warning("hash seed failed: %s", err)
                ROMarr._seed_state.update(status="failed", error=str(err))

        ROMarr._seed_thread = _threading.Thread(
            target=run, name="romarr-hash-seed", daemon=True)
        ROMarr._seed_thread.start()
        if not quiet:
            log.info("reading hashes from the library in the background")
        return {"ok": True, "started": True, **self.seed_status(),
                "detail": "Reading your library in the background. This page "
                          "does not have to stay open."}

    def index_hashes_from_library(self, progress: dict | None = None) -> dict:
        """Fill the hash index from the library server, not from disk.

        RomM stores a SHA1 against every rom it has scanned and serves it on
        the normal listing. Reading that is seconds of HTTP against a library
        an audit would need hours to walk -- and on a shelf of 166,578 entries
        the audit is not a thing anybody actually runs, which meant netplay
        was theoretically supported and practically unusable.

        These entries are recorded as UNVERIFIED. RomM's hash says what the
        file is; it does not say anybody checked it against No-Intro or
        Redump. An audit still upgrades them, and `HashIndex.add` prefers the
        verified copy when one turns up.
        """
        library = getattr(self, "library_server", None) or self.romm
        client = getattr(library, "_client", library)
        if not hasattr(client, "hashes"):
            return {"ok": False,
                    "error": "the attached library server does not publish "
                             "file hashes, so netplay cannot be seeded from "
                             "it -- run an audit instead"}
        from .dat import VERIFIED

        added = offset = seen = confirmed = 0
        truncated = ""
        while offset < 500_000:
            try:
                page, raw = client.hashes(limit=500, offset=offset)
            except Exception as err:                # noqa: BLE001 - reported
                if not added:
                    return {"ok": False, "error": f"library read failed: {err}"}
                # Partial is better than nothing, but a partial read that
                # reports plain success is how 63,500 of 166,578 looked like
                # a complete answer. Say where it stopped and why.
                log.warning("hash seed stopped at offset %d of the library: "
                            "%s", offset, err)
                if progress is not None:
                    progress["stopped_early"] = True
                    progress["error"] = str(err)
                truncated = str(err)
                break
            if not raw:
                break
            seen += raw
            for row in page:
                # The library server's hash says what a file IS. Whether it
                # is a good dump is a different claim, and only a DAT can
                # make it -- so check here rather than leaving the whole
                # index unverified until somebody runs an hours-long audit
                # over a library this size. That audit still upgrades what
                # a DAT does not cover; this just stops it being the only
                # way to ever see a verified flag.
                good = row["verified"]
                if not good and self.dats is not None:
                    good = self.dats.lookup(sha1=row["sha1"]).status == VERIFIED
                    if good:
                        confirmed += 1
                stored_platform = str(row["platform"] or "")
                resolved = resolve(stored_platform)
                if self.hashes.add(row["sha1"], row["name"],
                                   resolved.slug if resolved else stored_platform,
                                   good, row.get("path", "")):
                    added += 1
            if progress is not None:
                progress["seen"], progress["added"] = seen, added
                # Reported live, not only in the final result. Without this
                # the page showed "0 verified" for the twenty minutes the
                # walk takes while the flags were in fact being written --
                # which reads as a broken feature rather than a running one.
                progress["verified"] = confirmed
                # Save as we go: a restart part-way through should keep the
                # work already done rather than starting from nothing. It
                # lost 30,000 hashes to a restart once, which is exactly the
                # kind of thing that makes a feature feel unreliable.
                if seen % 2_500 < 500:
                    self.hashes.save()
            # Paginate on what the SERVER returned, never on what survived
            # filtering -- most of a large library has no hash, and a short
            # filtered page is the normal case rather than the last one.
            if raw < 500:
                break
            offset += 500
        self.hashes.save()
        log.info("seeded the hash index from the library: %d dump(s) with a "
                 "hash out of %d entries; %d known in total",
                 added, seen, len(self.hashes))
        without = max(0, seen - added)
        return {"ok": True, "added": added, "seen": seen,
                "total": len(self.hashes), "verified": confirmed,
                "stopped_early": bool(truncated), "error": truncated,
                "detail": (f"Stopped after {seen:,} entries: {truncated}. "
                           f"{added:,} hashes were kept; run it again to "
                           f"continue." if truncated else
                           f"Read {seen:,} entries and found {added:,} with a "
                          f"hash. Netplay can match those. The other "
                           f"{without:,} are catalogued entries your library "
                           f"has never scanned off a disk, so there is "
                           f"nothing to match them on. "
                           + (f"{confirmed:,} matched a No-Intro or Redump "
                              f"dump and are marked verified."
                              if confirmed else
                              "None matched a DAT, so all are unverified -- "
                              "check the DAT directory under Settings."))}

    def save_peers(self) -> None:
        """Persist relationships. Called after every change to one."""
        self.store.settings["_peers"] = self.federation.dump()
        self.store.save()

    def claim_invitation(self, link: str, code: str) -> dict:
        """Finish a friend's invitation from a link and a typed claim code.

        `/peer/redeem` stores a relationship and stops -- the inviter never
        hears about it, and the first thing either side notices is a shelf
        that answers 401. That is survivable when the blob already contains
        the durable token. It is not survivable here: a claim code is worth
        nothing after it is spent, so the exchange has to happen now or the
        friend is left holding eight dead characters.

        So this one calls the server named in the link, hands over the code,
        and keeps the token that comes back. The address it calls is read
        from the link rather than typed, which is why the UI shows it before
        this runs: a link is a thing somebody else wrote.
        """
        import requests as _rq

        from .federation import Peer, parse_invite_link
        try:
            invite = parse_invite_link(link)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not str(code or "").strip():
            return {"ok": False,
                    "error": "the claim code is missing. It travels "
                             "separately from the link on purpose -- ask your "
                             "friend for the eight characters"}
        # Sent so the inviter's Friends page can call back. Read fresh from
        # settings for the same reason minting does: an operator who set a
        # public URL five minutes ago should not have to restart to use it.
        # Normalized to an absolute URL before it leaves: a scheme-less
        # public_url stored on THEIR side would break their callback to us the
        # same way a scheme-less peer URL breaks ours.
        from .federation import ensure_scheme
        mine = ensure_scheme(str(self.store.settings.get("public_url")
                                 or self.federation.url or ""))
        try:
            response = _rq.post(
                invite["url"] + "/api/v1/peer/accept",
                json={"peer_id": invite["peer_id"], "secret": str(code),
                      "name": self.federation.name, "url": mine},
                timeout=20)
        except _rq.RequestException as err:
            return {"ok": False,
                    "error": f"could not reach {invite['url']}: {err}"}
        body = {}
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok:
            return {"ok": False,
                    "error": str(body.get("error")
                                 or f"{invite['url']} answered HTTP "
                                    f"{response.status_code}")}
        token = str(body.get("token") or "")
        if not token:
            # An older ROMarr accepts the handshake and returns no token, so
            # the relationship would look made and authenticate as nobody
            # forever. Refuse loudly instead of storing a peer that cannot
            # work.
            return {"ok": False,
                    "error": "that server completed the handshake but sent no "
                             "token back, so there is nothing to talk to it "
                             "with. It is probably running a ROMarr from "
                             "before invitation links -- ask for the older "
                             "pasted invitation instead"}
        peer = Peer(peer_id=invite["peer_id"],
                    name=(str(body.get("name") or "") or invite["name"]
                          or invite["url"]),
                    url=str(body.get("url") or "") or invite["url"],
                    token=token,
                    # Confirmed here, like a redeemed blob: I typed the code
                    # my friend gave me, which is the consent the second step
                    # exists to establish. Their side still holds me
                    # unconfirmed until they say so.
                    confirmed=True)
        self.federation.peers[peer.peer_id] = peer
        self.save_peers()
        out = {"ok": True, "peer_id": peer.peer_id, "name": peer.name,
               "detail": f"Connected to {peer.name}. They confirm you on "
                         f"their side before you can see anything."}
        if not mine:
            out["warning"] = ("Your ROMarr has no public URL set, so your "
                              "friend's server has no address to call you "
                              "back on. Set it under Settings -> General.")
        return out

    class _RommDump:
        """One of a RomM friend's files, shaped like a hash-index entry.

        netplay_answer reads `.sha1`, `.name` and `.verified` off whatever it
        is handed. Adapting here means a RomM friend goes through the exact
        same verdict logic as a ROMarr one rather than a parallel copy that
        could drift into disagreeing about what "mismatch" means.
        """

        __slots__ = ("sha1", "name", "platform", "verified")

        def __init__(self, row):
            self.sha1 = row.get("sha1", "")
            self.name = row.get("title", "")
            self.platform = (getattr(resolve(row.get("platform", "")), "slug", "")
                             or row.get("platform", ""))
            self.verified = bool(row.get("verified"))

    def _romm_friend_client(self, peer):
        """A RomM client pointed at a friend's server, using their account.

        Normalized at use as well as at store: peer rows written before the
        normalization existed may still hold a scheme-less address, and a
        RommConfig handed one would fail the same un-sendable way.
        """
        from .clients import Romm, RommConfig
        from .federation import ensure_scheme
        return Romm(RommConfig(base_url=ensure_scheme(peer.url),
                               username=peer.username,
                               password=peer.password,
                               api_token=peer.token if not peer.username
                               else "", timeout=30, read_only=True))

    def _friend(self, peer_id: str):
        """The peer I am about to call, or a reason I cannot."""
        peer = self.federation.peers.get(str(peer_id or ""))
        if peer is None:
            return None, "no such friend"
        if not peer.confirmed:
            return None, ("this friend is not confirmed yet -- confirm them "
                          "before asking their server for anything")
        if not peer.url:
            return None, ("this friend's invitation carried no address, so "
                          "there is nowhere to call. Ask them to set their "
                          "public URL and send a fresh invitation.")
        return peer, ""

    def _call_friend(self, peer, method: str, path: str, payload=None,
                     timeout: int = 20):
        """One request to a friend's server, as a server rather than a user.

        Their address may have been typed without a scheme, so every candidate
        `url_candidates` offers is tried in order (https first, then http for
        a scheme-less address) and the first that answers wins. A
        `MissingSchema` -- the old failure -- cannot happen, because a
        scheme-less address now produces two absolute URLs instead of one
        un-sendable string.
        """
        import requests as _rq
        from .federation import url_candidates

        addresses = getattr(peer, "addresses", None)
        candidates = addresses() if callable(addresses) else url_candidates(peer.url)
        if not candidates:
            return None, (f"{peer.name}'s address {peer.url!r} is not a URL "
                          "ROMarr can call -- set a public address like "
                          "https://their.server")
        lan = set(url_candidates(getattr(peer, "lan_url", "")))
        last_err = ""
        for base in candidates:
            url = base.rstrip("/") + path
            try:
                # A home-network address that does not answer means "not at
                # home"; give up on it quickly and try the public address.
                response = _rq.request(method, url, headers=peer.headers(),
                                       json=payload,
                                       timeout=(3, timeout) if base in lan else timeout)
            except _rq.RequestException as err:
                # This candidate did not answer. Try the next scheme before
                # giving up -- an https-only guess that hits a plain-http LAN
                # box is exactly the case this loop exists for.
                last_err = f"could not reach {peer.name}: {err}"
                continue
            if response.status_code == 401:
                return None, (f"{peer.name} refused the credential -- they may "
                              f"have removed you, or not confirmed you yet")
            if not response.ok:
                return None, f"{peer.name} answered HTTP {response.status_code}"
            try:
                return response.json(), ""
            except ValueError:
                return None, f"{peer.name} sent something that was not JSON"
        return None, last_err or f"could not reach {peer.name}"

    #: A friend's shelf is refetched at most this often. Their library does
    #: not change per keystroke, and filtering happens here.
    FRIEND_SHELF_TTL = 120.0

    #: The most rows held for one friend's shelf. Far past any real library,
    #: and a ceiling on what a misbehaving server can make this one hold.
    FRIEND_SHELF_MAX = 500_000

    def _fetch_friend_shelf(self, peer) -> tuple[dict | None, str]:
        """A friend's whole shared shelf, a page at a time.

        The first request carries no paging, so a friend on an older ROMarr
        answers it as before; one that reports a `total` is asked for the
        rest. Platforms are canonicalised on the way in, so a friend whose
        server names one console two ways still shows it once.
        """
        body, err = self._call_friend(peer, "GET", "/api/v1/peer/shelf")
        if body is None:
            return None, err
        rows = self._shelf_rows(body)
        total = body.get("total")
        while isinstance(total, int) and len(rows) < min(total, self.FRIEND_SHELF_MAX):
            page, err = self._call_friend(
                peer, "GET", f"/api/v1/peer/shelf?offset={len(rows)}")
            if page is None:
                return None, err
            more = self._shelf_rows(page)
            if not more:
                break
            rows.extend(more)
        return {**body, "items": rows[:self.FRIEND_SHELF_MAX]}, ""

    @staticmethod
    def _shelf_rows(body: dict) -> list[dict]:
        return [{**row, "platform": platform_slug(str(row.get("platform") or ""))}
                for row in (body.get("items") or []) if isinstance(row, dict)]

    def friend_shelf(self, peer_id: str, *, q: str = "", platform: str = "",
                     offset: int = 0, limit: int = 200,
                     refresh: bool = False) -> dict:
        """Browse what a friend shares with me.

        RomM serves a page on demand. For ROMarr peers, cache their shared
        shelf locally for browsing and search.
        """
        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why, "items": [], "total": 0}

        if peer.kind == "romm":
            from urllib.parse import urlsplit

            from .federation import ensure_scheme

            limit = max(1, min(int(limit or 200), 1000))
            offset = max(0, int(offset or 0))
            try:
                base = ensure_scheme(peer.url).rstrip("/")
                address = urlsplit(base)
                if address.scheme not in ("https", "http") or not address.hostname or address.username:
                    return {"ok": False, "error": "RomM friend address must be an HTTP(S) URL"}
                page = self._romm_friend_client(peer).friend_page(
                    limit=limit, offset=offset, q=q.strip(), platform=platform)
            except (requests.RequestException, ValueError) as err:
                return {"ok": False, "error": f"could not read RomM's library: {type(err).__name__}",
                        "items": [], "total": 0}
            for row in page["items"]:
                row["play_url"] = base + "/rom/" + row["rom_id"]
                row["downloadable"] = bool(row["downloadable"] and resolve(row["platform"]))
                row.pop("filename", None)
            return {**page, "shelf_total": page["total"], "offset": offset, "limit": limit,
                    "ok": True, "friend": peer.name, "kind": "romm", "access": "catalogue",
                    "my_access": peer.access}

        cached = self._friend_shelves.get(peer.peer_id)
        if refresh or cached is None or \
                (time.monotonic() - cached[1]) > self.FRIEND_SHELF_TTL:
            body, err = self._fetch_friend_shelf(peer)
            if body is None:
                if cached is None:
                    return {"ok": False, "error": err, "items": [], "total": 0}
                # Serve what we last saw rather than blanking the page.
                rows = cached[0]
                remote_access = cached[2] if len(cached) > 2 else "catalogue"
                return {**self._slice_shelf(rows, q, platform, offset, limit),
                        "ok": True, "stale": True, "error": err,
                        "friend": peer.name, "access": remote_access,
                        "my_access": peer.access}
            rows = body["items"]
            remote_access = str(body.get("access") or (
                "fetch" if any(r.get("fetchable") for r in rows) else "catalogue"))
            remote_scope = str(body.get("scope") or "")
            self._friend_shelves[peer.peer_id] = (rows, time.monotonic(),
                                                  remote_access, remote_scope)
        entry = self._friend_shelves[peer.peer_id]
        rows = entry[0]
        remote_access = entry[2] if len(entry) > 2 else "catalogue"
        remote_scope = entry[3] if len(entry) > 3 else ""
        return {**self._slice_shelf(rows, q, platform, offset, limit),
                "ok": True, "friend": peer.name, "access": remote_access,
                "remote_scope": remote_scope, "my_access": peer.access}

    @staticmethod
    def _slice_shelf(rows, q: str, platform: str, offset: int,
                     limit: int) -> dict:
        needle = str(q or "").strip().lower()
        slug = str(platform or "").strip().lower()
        matched = [r for r in rows
                   if (not needle or needle in str(r.get("title", "")).lower())
                   and (not slug or str(r.get("platform", "")).lower() == slug)]
        platforms = sorted({str(r.get("platform", "")) for r in rows if
                            r.get("platform")})
        offset = max(0, int(offset or 0))
        limit = max(1, min(int(limit or 200), 1000))
        return {"items": matched[offset:offset + limit],
                "total": len(matched), "shelf_total": len(rows),
                "offset": offset, "limit": limit, "platforms": platforms,
                "platform_names": {slug: plat.name for slug in platforms
                                   if (plat := by_slug(slug)) is not None}}

    def friend_want(self, peer_id: str, title: str, platform: str) -> dict:
        """Add something off a friend's shelf to MY wanted list.

        This is what `catalogue` access means and why it is the default: I
        saw it at theirs, and my own indexers go and find it. Nothing is
        fetched from my friend, so seeing a shelf never turns the person
        showing it into a distributor.
        """
        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why}
        if not str(title or "").strip():
            return {"ok": False, "error": "no title"}
        self.store.want(title, platform)
        self.store.record(Event(
            kind="wanted", game=title, platform=platform,
            detail=f"added from {peer.name}'s shelf"))
        self.store.save()
        return {"ok": True, "title": title, "platform": platform,
                "detail": f"added to Wanted -- your indexers will look for it"}

    # -- P2P friend file transfers & bulk platform recovery -----------------

    def _p2p_state(self):
        with self._lock:
            if not hasattr(self, "_p2p_transfers"):
                self._p2p_transfers: list[dict] = []
                self._p2p_cancel: set[str] = set()
                self._p2p_worker = None
            return self._p2p_transfers, self._p2p_cancel

    def friend_transfers_status(self) -> dict:
        """Snapshot of active and recent P2P downloads from friends."""
        transfers, _ = self._p2p_state()
        with self._lock:
            active = sum(1 for t in transfers if t["state"] in ("queued", "downloading", "importing"))
            rows = [dict(t) for t in transfers[-60:]]
        return {"ok": True, "active": active, "items": list(reversed(rows))}

    def friend_transfers_cancel(self, transfer_id: str = "", cancel_all: bool = False) -> dict:
        """Cancel one or all active/queued P2P friend transfers."""
        transfers, cancel_set = self._p2p_state()
        cancelled = 0
        with self._lock:
            for item in transfers:
                if item["state"] not in ("queued", "downloading"):
                    continue
                if cancel_all or item["id"] == transfer_id:
                    cancel_set.add(item["id"])
                    if item["state"] == "queued":
                        item["state"] = "cancelled"
                        item["detail"] = "Cancelled before starting"
                    cancelled += 1
        return {"ok": True, "cancelled": cancelled}

    # -- emulators from a linked ROMarr ---------------------------------------

    def runtime_manager(self):
        """The emulator setup manager, able to take emulators from a linked ROMarr.

        When the operator has picked a friend (normally their own server) as
        the emulator source, an emulator that is missing here is copied from
        that friend's emulators folder before ROMarr looks on the internet.
        """
        from .runtime_setup import RuntimeSetupManager

        manager = RuntimeSetupManager(self.store.path.parent)
        source = str(self.store.settings.get("emulator_source_peer") or "")
        if source and source in self.federation.peers:
            manager.peer_installer = lambda slug: self.install_emulator_from_source(slug)
        return manager

    def friend_emulators(self, peer_id: str) -> dict:
        """The emulator packages a friend shares with me, marked against this computer."""
        from .peer_emulators import this_host
        from .runtime_setup import RuntimeSetupManager

        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why}
        if peer.kind != "romarr":
            return {"ok": False, "error": "emulators can be copied from a ROMarr friend only"}
        body, err = self._call_friend(peer, "GET", "/api/v1/peer/shelf?emulators=1")
        if body is None:
            return {"ok": False, "error": err}
        manager = RuntimeSetupManager(self.store.path.parent)
        host = this_host()
        items = []
        for row in body.get("items") or []:
            if not isinstance(row, dict):
                continue
            slug = str(row.get("slug") or "")
            item = {k: row.get(k) for k in ("entry", "name", "kind", "slug", "host", "bytes")}
            item["fits_this_computer"] = (row.get("kind") != "installer"
                                          and str(row.get("host") or "") in ("", host))
            try:
                item["installed"] = bool(slug and manager.find_emulator_binary(slug))
            except ValueError:
                item["installed"] = False
            items.append(item)
        return {"ok": True, "friend": peer.name, "items": items, "host": host,
                "source": str(self.store.settings.get("emulator_source_peer") or "") == peer.peer_id}

    def friend_install_emulator(self, peer_id: str, entry: str) -> dict:
        """Copy one emulator package from a friend and install it here, checked."""
        import shutil
        from urllib.parse import quote
        from .peer_emulators import MAX_PACKAGE, guess_slug, install_package
        from .peer_transfer import TransferCancelled, staging_key
        from .runtime_setup import BINARY_HINTS

        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why}
        if peer.kind != "romarr":
            return {"ok": False, "error": "emulators can be copied from a ROMarr friend only"}
        entry = str(entry or "").strip()
        if not entry:
            return {"ok": False, "error": "choose an emulator to install"}
        lock = self.__dict__.setdefault("_emulator_install_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            return {"ok": False, "error": "another emulator is being installed; try again in a moment"}
        staging = Path(self.store.path).parent / "peer-staging" / staging_key(peer.peer_id, "emulator", entry)
        try:
            headers = peer.headers()
            query = f"emulator={quote(entry)}"
            manifest = self._peer_manifest(peer, peer.addresses(), headers, query)
            if manifest is None:
                return {"ok": False, "error": f"{peer.name} runs an older ROMarr that cannot share emulators"}
            files = manifest.get("files") or []
            if sum(int((f or {}).get("size") or 0) for f in files) > MAX_PACKAGE:
                return {"ok": False, "error": "that emulator package is larger than 4 GB"}
            slug = guess_slug(entry)
            if not slug:
                names = {Path(str((f or {}).get("path") or "")).name.casefold() for f in files}
                slug = next((s for s, hints in BINARY_HINTS.items()
                             if any(h.casefold() in names for h in hints)), "")
            job = {"id": "emu-" + staging.name[:8], "emulator": True, "title": entry,
                   "platform": "", "friend": peer.name, "filename": "", "bytes_done": 0,
                   "bytes_total": 0, "percent": 0.0, "speed_bps": 0, "detail": ""}
            staging.mkdir(parents=True, exist_ok=True)
            staged, _ = self._pull_manifest(peer, job, peer.addresses(), headers, manifest,
                                            staging, f"/api/v1/peer/shelf?{query}")
            digest = staging_key(peer.peer_id, entry, *(f"{f.get('path')}:{f.get('size')}" for f in files))
            result = install_package(self.store.path.parent, staged, entry=entry, slug=slug,
                                     friend=peer.name, digest=digest,
                                     scanner=self.scan_installation)
            shutil.rmtree(staging, ignore_errors=True)
            if result.get("ok"):
                # Installed is not ready: write the recommended settings for
                # every system this emulator runs that has none yet.
                from .peer_emulators import configure_for
                result["configured"] = configure_for(self.store.path.parent, result["slug"])
            return result
        except TransferCancelled:
            return {"ok": False, "error": "cancelled"}
        except Exception as err:  # noqa: BLE001
            log.warning("Emulator copy from a friend failed: %s", type(err).__name__)
            return {"ok": False, "error": str(err)}
        finally:
            lock.release()

    def friend_install_emulators(self, peer_id: str) -> dict:
        """Install every emulator a friend shares that fits here and is missing."""
        listing = self.friend_emulators(peer_id)
        if not listing.get("ok"):
            return listing
        installed, failed, seen = [], [], set()
        for row in listing["items"]:
            slug = row.get("slug") or ""
            if not slug or slug in seen or row.get("installed") or not row.get("fits_this_computer"):
                continue
            seen.add(slug)
            result = self.friend_install_emulator(peer_id, row["entry"])
            (installed if result.get("ok") else failed).append(
                {"entry": row["entry"], "slug": slug,
                 **({} if result.get("ok") else {"error": result.get("error", "")})})
        return {"ok": not failed, "installed": installed, "failed": failed,
                "detail": f"Installed {len(installed)} emulator(s) from {listing['friend']}"}

    def install_emulator_from_source(self, slug: str) -> dict | None:
        """Take one emulator from the chosen linked ROMarr, or None to fall back."""
        peer_id = str(self.store.settings.get("emulator_source_peer") or "")
        if not peer_id:
            return None
        listing = self.friend_emulators(peer_id)
        if not listing.get("ok"):
            return None
        for row in listing["items"]:
            if row.get("slug") == slug and row.get("fits_this_computer"):
                result = self.friend_install_emulator(peer_id, row["entry"])
                if result.get("ok"):
                    return result
        return None

    def copy_bios_from_folder(self, names, platform: str = "") -> dict:
        """Copy missing BIOS files from this ROMarr's own BIOS folder.

        The folder is usually a network share laid out one folder per
        platform; the file in the folder for `platform` is preferred. A file
        already in the emulators' BIOS folder is never replaced.
        """
        import shutil
        from . import presets
        from .peer_emulators import bios_file

        folder = self.bios_folder()
        if folder is None:
            return {"ok": False, "error": "no BIOS folder chosen", "copied": [], "missing": list(names or ())}
        bios_dir = Path(presets.get_directories(self.store.path.parent)["bios_dir"])
        bios_dir.mkdir(parents=True, exist_ok=True)
        try:
            same = bios_dir.resolve() == folder.resolve()
        except OSError:
            same = False
        copied, missing = [], []
        for name in names or ():
            name = Path(str(name)).name
            if not name or (bios_dir / name).exists():
                continue
            found = None if same else bios_file(folder, name, platform)
            if found is None:
                missing.append(name)
                continue
            try:
                shutil.copy2(found, bios_dir / name)
                copied.append(name)
            except OSError:
                missing.append(name)
        return {"ok": not missing, "copied": copied, "missing": missing}

    def set_bios_folder(self, path: str) -> dict:
        """Choose the BIOS folder ("" finds `bios/` in or beside a library).

        Missing BIOS files are copied from it when a system is set up here,
        and it is the folder shared with friends allowed emulators and BIOS.
        """
        path = str(path or "").strip().strip('"')
        if path and not Path(path).is_dir():
            return {"ok": False, "error": "that folder cannot be reached from this computer"}
        self.store.settings["bios_share_path"] = path
        self.store.save()
        found = self.bios_folder()
        return {"ok": True, "folder": str(found or "")}

    def fetch_bios_from_source(self, names, platform: str = "") -> dict:
        """Copy missing BIOS files from the chosen linked ROMarr into this ROMarr's BIOS folder.

        Each file is checked against the friend's SHA-256, and a file already
        here is never replaced.
        """
        import shutil
        from urllib.parse import quote
        from . import presets
        from .peer_transfer import staging_key

        peer_id = str(self.store.settings.get("emulator_source_peer") or "")
        peer, why = self._friend(peer_id) if peer_id else (None, "no emulator source chosen")
        if peer is None:
            return {"ok": False, "error": why, "copied": []}
        bios_dir = Path(presets.get_directories(self.store.path.parent)["bios_dir"])
        bios_dir.mkdir(parents=True, exist_ok=True)
        copied, failed = [], []
        for name in names or ():
            name = Path(str(name)).name
            if not name or (bios_dir / name).exists():
                continue
            staging = Path(self.store.path).parent / "peer-staging" / staging_key(peer.peer_id, "bios", name)
            try:
                query = f"bios={quote(name)}" + (f"&platform={quote(platform)}" if platform else "")
                manifest = self._peer_manifest(peer, peer.addresses(), peer.headers(), query)
                if manifest is None:
                    raise ValueError(f"{peer.name} runs an older ROMarr")
                job = {"id": "bios-" + staging.name[:8], "emulator": True, "title": name,
                       "platform": "", "friend": peer.name, "filename": "", "bytes_done": 0,
                       "bytes_total": 0, "percent": 0.0, "speed_bps": 0, "detail": ""}
                staging.mkdir(parents=True, exist_ok=True)
                staged, _ = self._pull_manifest(peer, job, peer.addresses(), peer.headers(),
                                                manifest, staging, f"/api/v1/peer/shelf?{query}")
                shutil.copy2(staged, bios_dir / name)
                copied.append(name)
            except Exception as err:  # noqa: BLE001
                failed.append({"file": name, "error": str(err)})
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        return {"ok": not failed, "copied": copied, "failed": failed}

    def make_ready_to_play(self, platform_slug: str) -> dict:
        """Set a system up so a copied game plays: emulator, core, settings and BIOS.

        Emulators and BIOS come from the chosen linked ROMarr first (your own
        server), and only then from the emulator's official downloads. A
        system that is already set up is left as it is.
        """
        from . import presets

        try:
            presets.resolve_system(platform_slug)
        except ValueError:
            return {"ok": False, "status": "unsupported",
                    "detail": "ROMarr has no emulator setup for this system yet"}
        manager = self.runtime_manager()
        readiness = manager.system_readiness(platform_slug)
        if readiness.get("status") not in ("ready", "missing_bios"):
            manager.setup_system(platform_slug, scanner=self.scan_installation)
            readiness = manager.system_readiness(platform_slug)
        bios = readiness.get("bios") or {}
        wanted = [*(bios.get("missing") or ()),
                  *(n for n in bios.get("optional") or () if n not in (bios.get("present") or ()))]
        if wanted:
            # Your own BIOS folder first (a share on this network), then the
            # linked ROMarr chosen as the emulator source.
            local = self.copy_bios_from_folder(wanted, platform_slug)
            still = [n for n in wanted if n not in local.get("copied", ())]
            if still and self.store.settings.get("emulator_source_peer"):
                self.fetch_bios_from_source(still, platform_slug)
            readiness = manager.system_readiness(platform_slug)
        return {"ok": readiness.get("status") == "ready", "status": readiness.get("status", ""),
                "detail": readiness.get("next_action", "")}

    def ready_to_play_enabled(self) -> bool:
        """Whether copied games get their emulator set up here (on by default on a desktop)."""
        value = self.store.settings.get("ready_to_play_after_transfer")
        if value is None:
            return os.environ.get("ROMARR_DESKTOP") == "1"
        return bool(value)

    def set_emulator_source(self, peer_id: str) -> dict:
        """Choose which linked ROMarr emulators are copied from (or none)."""
        peer_id = str(peer_id or "")
        if peer_id and peer_id not in self.federation.peers:
            return {"ok": False, "error": "no such friend"}
        self.store.settings["emulator_source_peer"] = peer_id
        self.store.save()
        return {"ok": True, "source": peer_id}

    # -- save sync ------------------------------------------------------------

    def save_folders(self):
        """This device's save folders: the ones set on the Friends page, else ROMarr's own.

        The defaults are where ROMarr's own RetroArch setup keeps saves and
        save states, so a desktop set up by ROMarr syncs with no paths typed.
        Without that setup, a RetroArch installed the usual way on Linux,
        Windows, macOS or Android is used instead when one is found.
        """
        from . import presets
        from .save_sync import SaveFolders, retroarch_config_folders, retroarch_folders
        data = Path(self.store.path).parent
        settings = self.store.settings
        own = {"saves": Path(presets.get_directories(data)["saves_dir"]),
               "states": data / "tools" / "retroarch" / "states"}
        # The RetroArch ROMarr sets up (presets and the core manager both
        # write this file) saves where its configuration says.
        own.update(retroarch_config_folders(data / "tools" / "retroarch" / "romarr-retroarch.cfg"))
        if not own["saves"].is_dir():
            found = retroarch_folders(android=os.environ.get("ROMARR_ANDROID") == "1"
                                      or host_platform.system() == "Android")
            own = found[0] if found else own
        roots = {
            "saves": Path(str(settings.get("save_sync_saves_path") or own["saves"])),
            "states": Path(str(settings.get("save_sync_states_path") or own["states"])),
        }
        with self._lock:
            cached = getattr(self, "_save_folders", None)
            if cached is None or cached.roots != roots:
                cached = SaveFolders(roots, data)
                self._save_folders = cached
        return cached

    def _save_sync_romm(self):
        """The RomM this device syncs saves with: the first RomM library.

        Only libraries that are set up now count. ``self.romm`` keeps the
        last default even after its library is removed, so it is used only
        before the library list has been read at all.
        """
        libraries = getattr(self, "game_libraries", None)
        backends = ([backend for _cfg, backend in libraries] if libraries is not None
                    else [self.romm])
        for backend in backends:
            if isinstance(backend, Romm) and backend.configured:
                return backend
        return None

    def save_sync_remotes(self) -> tuple[list, list[str]]:
        """The places this device syncs saves with, and notes on ones it cannot."""
        from functools import partial
        from .libraries import GaseousLibrary, RetromLibrary
        from .save_sync import (UNSUPPORTED_LIBRARIES, FolderRemote, PeerRemote, RommRemote,
                                romm_account)
        settings = self.store.settings
        remotes: list = []
        notes: list[str] = []
        for peer in list(self.federation.peers.values()):
            if peer.kind == "romarr" and peer.confirmed and peer.sync_saves:
                remotes.append(PeerRemote(peer, partial(self._peer_call, peer)))
        if settings.get("save_sync_romm"):
            romm = self._save_sync_romm()
            if romm is None:
                notes.append("RomM is switched on for save sync, but no RomM library is set up.")
            else:
                remotes.append(RommRemote(
                    romm._config.base_url, romm.assets_token, timeout=romm._config.timeout,
                    account=romm_account(str(getattr(romm._config, "username", "") or ""),
                                         str(getattr(romm._config, "api_token", "") or ""))))
        share = str(settings.get("save_sync_share_folder") or "").strip()
        if share:
            remotes.append(FolderRemote(Path(share)))
        backends = [backend for _cfg, backend in getattr(self, "game_libraries", None) or []]
        kinds = {("gaseous" if isinstance(b, GaseousLibrary) else
                  "retrom" if isinstance(b, RetromLibrary) else "") for b in backends + [self.romm]}
        notes += [UNSUPPORTED_LIBRARIES[kind] for kind in ("gaseous", "retrom") if kind in kinds]
        return remotes, notes

    def _peer_call(self, peer, method: str, path_qs: str, data: bytes | None = None,
                   headers: dict | None = None, read=None):
        """One peer-facing request, home network first.

        Returns the response, or with ``read`` the value ``read(response)``
        gives for a streamed response. The body is read inside the loop, so a
        home address that answers but stalls part way through the body is
        given up for the next address, as one that never answers is.
        """
        import requests as _rq
        from .federation import url_candidates

        lan = set(url_candidates(peer.lan_url))
        last = ""
        for base in peer.addresses():
            try:
                response = _rq.request(method, base.rstrip("/") + path_qs,
                                       headers={**peer.headers(), **(headers or {})}, data=data,
                                       timeout=(3 if base in lan else 15, 120),
                                       allow_redirects=False, stream=read is not None)
            except _rq.RequestException as err:
                last = str(err)
                continue
            if read is None:
                return response
            try:
                return read(response)
            except _rq.RequestException as err:
                last = str(err)
            finally:
                response.close()
        raise OSError(f"could not reach {peer.name}: {last}" if last
                      else f"{peer.name} has no address to call")

    def _save_sync_slot(self) -> threading.Lock:
        with self._lock:
            lock = getattr(self, "_save_sync_lock", None)
            if lock is None:
                lock = self._save_sync_lock = threading.Lock()
        return lock

    def save_sync_run(self, *, reserved: bool = False) -> dict:
        """Sync this device's saves with every place it is set to sync with.

        ``reserved`` means the caller already holds the one save sync slot
        (:meth:`save_sync_start` takes it before starting its thread); the
        slot is released here either way.
        """
        settings = self.store.settings
        lock = self._save_sync_slot()
        if not reserved:
            if not settings.get("save_sync_enabled"):
                return {"ok": False, "error": "Save sync is off on this device."}
            if not lock.acquire(blocking=False):
                return {"ok": False, "error": "Save sync is already running."}
        try:
            # The outcome is recorded before the slot is given back, so a pass
            # that starts later never has its result overwritten by this one,
            # and "not running" is only seen once this pass's result is in.
            try:
                result = self._save_sync_pass()
            except Exception as err:  # noqa: BLE001 - reported on the Friends page
                log.exception("save sync stopped")
                result = {"ok": False, "error": f"Save sync stopped: {err}"}
            self._save_sync_record(result)
            return result
        finally:
            lock.release()

    def _save_sync_pass(self) -> dict:
        from .save_sync import Ledger, merge_reports, sync_once
        settings = self.store.settings
        if not settings.get("save_sync_enabled"):
            return {"ok": False, "error": "Save sync is off on this device."}
        remotes, notes = self.save_sync_remotes()
        if not remotes:
            return {"ok": False, "notes": notes,
                    "error": "Choose a linked ROMarr, RomM or a shared folder to sync with."}
        folders = self.save_folders()
        ledger = Ledger(Path(self.store.path).parent / "save-sync" / "ledger.json")
        summary = merge_reports(sync_once(folders, remote, ledger) for remote in remotes)
        summary["notes"] = notes
        settings["save_sync_last"] = summary
        self.store.save()
        return {"ok": not summary["errors"], **summary}

    def _save_sync_record(self, result: dict) -> None:
        """Keep a pass that could not run for the Friends page; a pass that ran clears it."""
        if "error" in result:
            self._save_sync_failed(str(result["error"]))
        elif self.store.settings.pop("save_sync_failed", None) is not None:
            # Its own per-file errors are in save_sync_last.
            self.store.save()

    def save_sync_running(self) -> bool:
        lock = getattr(self, "_save_sync_lock", None)
        return bool(lock is not None and lock.locked())

    def save_sync_start(self) -> dict:
        """Run one save sync in the background; the Friends page polls for the result."""
        if not self.store.settings.get("save_sync_enabled"):
            return {"ok": False, "error": "Save sync is off on this device."}
        remotes, notes = self.save_sync_remotes()
        if not remotes:
            # Said now, not after a background pass nobody is watching.
            error = "Choose a linked ROMarr, RomM or a shared folder to sync with."
            self._save_sync_failed(error)
            return {"ok": False, "notes": notes, "error": error}
        # Take the one slot before starting a thread, so starts that arrive
        # together make one thread, not one each.
        lock = self._save_sync_slot()
        if not lock.acquire(blocking=False):
            return {"ok": True, "started": False, "running": True,
                    "message": "Save sync is already running."}
        try:
            threading.Thread(target=self._save_sync_worker, name="save-sync", daemon=True).start()
        except BaseException:
            lock.release()
            raise
        return {"ok": True, "started": True, "running": True,
                "message": "Syncing game saves in the background."}

    def _save_sync_worker(self) -> None:
        """One background pass; :meth:`save_sync_run` records how it went."""
        try:
            self.save_sync_run(reserved=True)
        except Exception:  # noqa: BLE001 - a background thread has nobody to raise to
            log.exception("save sync stopped")

    def _save_sync_failed(self, error: str) -> None:
        self.store.settings["save_sync_failed"] = {"error": error, "at": time.time()}
        self.store.save()

    def _save_sync_summary(self) -> str:
        # The scheduler runs every task on one thread; a slow linked device
        # must not hold up the others, so the sync runs on its own thread.
        result = self.save_sync_start()
        if not result.get("ok"):
            return str(result.get("error") or "Save sync did not start.")
        failed = self.store.settings.get("save_sync_failed") or {}
        if failed.get("error"):
            return f"{result.get('message') or ''}; the last pass did not run: {failed['error']}"
        last = self.store.settings.get("save_sync_last") or {}
        before = (f"; last pass: {last.get('uploaded', 0)} sent, {last.get('downloaded', 0)} "
                  f"received, {last.get('conflicts', 0)} conflicts") if last else ""
        return str(result.get("message") or "") + before

    def save_sync_status(self) -> dict:
        """The save sync card on the Friends page."""
        from .save_sync import folder_status
        settings = self.store.settings
        folders = self.save_folders()
        _remotes, notes = self.save_sync_remotes()
        return {
            "enabled": bool(settings.get("save_sync_enabled")),
            "running": self.save_sync_running(),
            "folders": folder_status(folders.roots),
            "saves_path": str(settings.get("save_sync_saves_path") or ""),
            "states_path": str(settings.get("save_sync_states_path") or ""),
            "romm": bool(settings.get("save_sync_romm")),
            "romm_available": self._save_sync_romm() is not None,
            "share_folder": str(settings.get("save_sync_share_folder") or ""),
            "peers": [{"peer_id": p.peer_id, "name": p.name, "sync_saves": p.sync_saves,
                       "share_saves": p.share_saves}
                      for p in self.federation.peers.values() if p.kind == "romarr"],
            "notes": notes,
            "last": settings.get("save_sync_last") or {},
            "failed": settings.get("save_sync_failed") or {},
            "backups": folders.backups()[:200],
        }

    def save_sync_configure(self, body: dict) -> dict:
        """Switch save sync on or off for this device and choose what it syncs with."""
        updates: dict = {}
        for key, setting in (("saves_path", "save_sync_saves_path"),
                             ("states_path", "save_sync_states_path"),
                             ("share_folder", "save_sync_share_folder")):
            if body.get(key) is None:
                continue
            value = str(body.get(key) or "").strip()
            if value and not Path(value).is_absolute():
                return {"ok": False, "error": f"{value} is not a full folder path"}
            if value and key == "share_folder" and not Path(value).is_dir():
                return {"ok": False, "error": f"{value} cannot be reached from this device"}
            updates[setting] = value
        if body.get("enabled") is not None:
            updates["save_sync_enabled"] = bool(body.get("enabled"))
        if body.get("romm") is not None:
            updates["save_sync_romm"] = bool(body.get("romm"))
        missing = object()
        previous = {key: self.store.settings.get(key, missing) for key in updates}
        self.store.settings.update(updates)
        try:
            self.store.save(raise_on_error=True)
        except OSError as err:
            # Not saved, so not changed: the next start would read the old values.
            for key, value in previous.items():
                if value is missing:
                    self.store.settings.pop(key, None)
                else:
                    self.store.settings[key] = value
            return {"ok": False, "error": f"The settings could not be saved: {err}"}
        return {"ok": True, **self.save_sync_status()}

    def save_sync_restore(self, backup_id: str) -> dict:
        """Put a kept copy of a save back, keeping the current one as a backup too."""
        try:
            return self.save_folders().restore(str(backup_id or ""))
        except ValueError as err:
            return {"ok": False, "error": str(err)}

    def set_emulators_share_path(self, path: str) -> dict:
        """Choose this server's emulators folder ("" finds `emulators/` in a library)."""
        path = str(path or "").strip()
        if path and not Path(path).is_dir():
            return {"ok": False, "error": "that folder does not exist on this server"}
        self.store.settings["emulators_share_path"] = path
        self.store.save()
        found = self.shared_emulators_dir()
        return {"ok": True, "folder": str(found or "")}

    def friend_transfer_retry(self, transfer_id: str) -> dict:
        """Queue a failed transfer again. Files already received are kept."""
        transfers, cancel_set = self._p2p_state()
        with self._lock:
            job = next((t for t in transfers if t["id"] == str(transfer_id or "")), None)
            if job is None:
                return {"ok": False, "error": "no such transfer"}
            if job["state"] not in ("failed", "cancelled"):
                return {"ok": False, "error": "only a failed or cancelled transfer can be retried"}
            cancel_set.discard(job["id"])
            job.update(state="queued", error="", speed_bps=0,
                       detail=("Queued to resume" if job.get("resumable")
                               else f"Queued from {job['friend']}"))
        self._ensure_p2p_worker()
        return {"ok": True, "job": dict(job)}

    def friend_fetch(self, peer_id: str, title: str, platform: str = "",
                     sha1: str = "", rom_id: str = "") -> dict:
        """Enqueue a direct P2P download of one game from a friend's server."""
        import secrets
        from . import lxc_update
        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why}
        romm_file = None
        if peer.kind == "romm":
            try:
                rom = self._romm_friend_client(peer).friend_rom(
                    str(rom_id or ""), title=str(title or "").strip(),
                    platform=str(platform or "").strip())
            except (requests.RequestException, ValueError):
                return {"ok": False, "error": "Could not read that game from your RomM friend's account"}
            if not rom["downloadable"] or not resolve(rom["platform"]):
                return {"ok": False, "error": "This entry has no single downloadable file ROMarr can import"}
            title, platform = rom["title"], rom["platform"]
            sha1 = rom["sha1"] if re.fullmatch(r"[0-9a-f]{40}", rom["sha1"]) else ""
            romm_file = {"id": rom["rom_id"], "filename": rom["filename"]}
        elif peer.kind != "romarr":
            return {"ok": False, "error": "Unsupported friend connection"}
        title = str(title or "").strip()
        platform = str(platform or "").strip()
        chosen = resolve(platform) if platform else None
        if platform and chosen is None:
            return {"ok": False, "error": "unknown platform"}
        platform = chosen.slug if chosen else ""
        if not title:
            return {"ok": False, "error": "no title specified"}
        sha1 = str(sha1 or "").strip().lower()
        if sha1 and not re.fullmatch(r"[0-9a-f]{40}", sha1):
            return {"ok": False, "error": "sha1 must be 40 hex characters"}
        transfers, _ = self._p2p_state()
        job = {
            "id": secrets.token_hex(6),
            "peer_id": peer.peer_id,
            "friend": peer.name,
            "title": title,
            "platform": platform,
            "sha1": sha1,
            "romm_file": romm_file,
            "filename": "",
            "state": "queued",
            "bytes_done": 0,
            "bytes_total": 0,
            "percent": 0.0,
            "speed_bps": 0,
            "detail": f"Queued from {peer.name}",
            "error": "",
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._lock:
            if lxc_update.supported(self.store.path) and lxc_update.reserved() is not False:
                return {
                    "ok": False,
                    "reason": "lxc_update_pending",
                    "error": "An LXC update is in progress or its status is unclear. Refresh update status before starting a transfer.",
                }
            transfers.append(job)
            if len(transfers) > 200:
                terminal = ("done", "failed", "cancelled")
                excess = len(transfers) - 200
                pruned = []
                for t in transfers:
                    if excess > 0 and t["state"] in terminal:
                        excess -= 1
                        continue
                    pruned.append(t)
                transfers[:] = pruned
        self._ensure_p2p_worker()
        return {"ok": True, "job": dict(job), "detail": f"Queued '{title}' from {peer.name}"}

    def friend_sync_platform(self, peer_id: str, platform: str, *,
                             dry_run: bool = True, limit: int = 500) -> dict:
        """Compare a friend's platform against your library and optionally pull all missing games."""
        chosen = resolve(str(platform or "").strip())
        if chosen is None:
            return {"ok": False, "error": "choose a platform to compare"}
        plat = chosen.slug
        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "error": why}
        if peer.kind == "romm":
            return {"ok": False, "error": "Platform comparison requires a ROMarr friend. "
                    "You can browse and download individual games from RomM."}
        shelf = self.friend_shelf(peer_id, platform=plat, offset=0, limit=1, refresh=dry_run)
        if not shelf.get("ok"):
            return {"ok": False, "error": shelf.get("error") or "could not read friend's library"}
        # Compare against ALL rows on the friend's cached shelf for this platform
        # (not just the first page), so large platforms (>1,000 titles) never miss games.
        cached = self._friend_shelves.get(peer_id)
        all_rows = cached[0] if cached else (shelf.get("items") or [])
        remote_items = [
            r for r in all_rows
            if resolve(str(r.get("platform") or "")) == chosen
        ]
        games, _, _ = self._library_cache
        owned = {
            str(getattr(g, "name", "") or "").strip().lower()
            for g in (games or [])
            if self._is_local(g)
            and self._slug_of(g) == plat
        }
        missing = [
            {"title": r.get("title", ""), "platform": r.get("platform", plat),
             "verified": bool(r.get("verified", False))}
            for r in remote_items
            if str(r.get("title") or "").strip().lower() not in owned
        ]
        can_fetch = shelf.get("access") == "fetch"
        if dry_run:
            return {
                "ok": True,
                "friend": shelf.get("friend") or "",
                "platform": plat,
                "access": shelf.get("access") or "catalogue",
                "can_fetch": can_fetch,
                "remote_total": len(remote_items),
                "already_have": len(remote_items) - len(missing),
                "missing_count": len(missing),
                "missing": missing[:200],
            }
        if not can_fetch:
            return {
                "ok": False,
                "error": f"{shelf.get('friend') or 'This friend'} has not enabled 'Download from me' (fetch) for you yet.",
            }
        cap = max(1, min(int(limit or 500), 1000))
        queued = 0
        for item in missing[:cap]:
            res = self.friend_fetch(peer_id, item["title"], item["platform"])
            if res.get("ok"):
                queued += 1
            elif res.get("reason") == "lxc_update_pending":
                error = res["error"]
                if queued:
                    error = f"Queued {queued} before the update blocked the rest. {error}"
                return {**res, "error": error, "queued": queued, "missing_count": len(missing)}
        return {
            "ok": True,
            "friend": shelf.get("friend") or "",
            "platform": plat,
            "queued": queued,
            "missing_count": len(missing),
            "detail": f"Queued {queued} missing {plat} game(s) from {shelf.get('friend') or 'friend'}",
        }

    def _ensure_p2p_worker(self) -> None:
        with self._lock:
            worker = getattr(self, "_p2p_worker", None)
            if worker is not None and worker.is_alive():
                return
            worker = threading.Thread(target=self._p2p_worker_loop, name="romarr-p2p", daemon=True)
            self._p2p_worker = worker
            worker.start()

    def _p2p_worker_loop(self) -> None:
        from . import lxc_update
        from .peer_transfer import clear_stale_staging

        clear_stale_staging(Path(self.store.path).parent / "peer-staging")
        transfers, cancel_set = self._p2p_state()
        while True:
            job = None
            with self._lock:
                for item in transfers:
                    if item["state"] == "queued":
                        if item["id"] in cancel_set:
                            item["state"] = "cancelled"
                            continue
                        item["state"] = "downloading"
                        item["detail"] = f"Connecting to {item['friend']}…"
                        job = item
                        break
                if job is None:
                    self._p2p_worker = None
                    return
            with lxc_update.manual_import_slot(self.store.path) as admitted:
                if admitted:
                    self._run_one_p2p_transfer(job)
                else:
                    with self._lock:
                        job["state"] = "failed"
                        job["error"] = "An LXC update is switching builds. Try again when ROMarr is back."

    def _run_one_p2p_transfer(self, job: dict) -> None:
        """Copy one game from a friend, resuming and checking every file.

        A friend running this version of ROMarr answers a manifest request
        with every file of the game, and each one is downloaded with resume
        and checked against the friend's SHA-256 before the game is imported.
        An older friend, or a RomM friend, sends one file the old way (still
        resumable). Partial files stay in a staging folder named for the game
        and the friend, so a failed or interrupted transfer picks up where it
        stopped when it is retried -- even after a restart.
        """
        import requests as _rq
        import shutil
        from urllib.parse import quote
        from .dat import hash_file
        from .peer_transfer import TransferCancelled, staging_key

        _, cancel_set = self._p2p_state()
        peer = self.federation.peers.get(job["peer_id"])
        if peer is None or not peer.confirmed:
            job["state"], job["error"] = "failed", "peer is no longer connected"
            return
        bases = peer.addresses()
        if not bases:
            job["state"], job["error"] = "failed", "peer has no reachable URL"
            return

        romm_file = job.get("romm_file")
        staging_dir = (Path(self.store.path).parent / "peer-staging"
                       / staging_key(peer.peer_id, job["title"], job["platform"],
                                     job.get("sha1", ""),
                                     str((romm_file or {}).get("id") or "")))
        finished = False
        try:
            headers = self._romm_friend_client(peer)._headers() if romm_file else peer.headers()
            if romm_file and not headers.get("Authorization"):
                raise ValueError("RomM refused the stored login")
            game_query = f"title={quote(job['title'])}&platform={quote(job['platform'])}"
            if job.get("sha1"):
                game_query += f"&sha1={quote(job['sha1'])}"
            manifest = None if romm_file else self._peer_manifest(peer, bases, headers, game_query)
            staging_dir.mkdir(parents=True, exist_ok=True)
            os.utime(staging_dir)
            if manifest is not None:
                dest, plat = self._pull_manifest(peer, job, bases, headers, manifest,
                                                 staging_dir, f"/api/v1/peer/shelf?{game_query}")
            else:
                dest, plat = self._pull_single(peer, job, bases, headers, staging_dir,
                                               romm_file, game_query)

            expected_sha1 = job.get("sha1", "")
            if expected_sha1 and dest.is_file():
                from .quarantine import raw_sha1
                received_sha1 = raw_sha1(dest) if romm_file else hash_file(dest)["sha1"]
                if received_sha1 != expected_sha1:
                    dest.unlink(missing_ok=True)
                    raise ValueError("the received file does not match the requested SHA1")
            with self._lock:
                if job["id"] in cancel_set:
                    job["state"], job["detail"] = "cancelled", "Cancelled"
                    finished = True
                    return
                job["state"] = "importing"
                job["percent"] = 100.0
                job["detail"] = f"Verifying & importing {job['filename']}…"
            # A game of several files (a disc and its tracks, a PC game
            # folder) cannot pass the by-name identity check yet, which
            # handles one file at a time. Every one of its files was checked
            # against the owner's own SHA-256 on the way in, and the import
            # below still scans it; so it is filed as the owner holds it.
            identity = expected_sha1 or (
                "owner-sha256" if manifest is not None and len(manifest.get("files") or ()) > 1
                else "")
            adopted = self.adopt(str(dest), plat, force=False,
                                 friend_request=(job["title"], job["friend"], identity))
            finished = True
            if adopted.get("ok"):
                job["resumable"] = False
                job["detail"] = f"Imported {job['filename']} from {job['friend']}"
                if self.ready_to_play_enabled() and plat:
                    job["detail"] += " · setting up the emulator…"
                    try:
                        setup = self.make_ready_to_play(plat)
                    except Exception as err:  # noqa: BLE001 -- the game is imported either way
                        setup = {"ok": False, "detail": f"emulator setup failed: {err}"}
                    job["ready_to_play"] = bool(setup.get("ok"))
                    job["detail"] = (f"Imported {job['filename']} from {job['friend']} · "
                                     + ("ready to play" if setup.get("ok")
                                        else (setup.get("detail") or "emulator not set up")))
                job["state"] = "done"
            else:
                refused = (adopted.get("refused") or [{}])[0]
                job["state"] = "failed"
                job["error"] = refused.get("reason") or adopted.get("reason") or adopted.get("error") or "Import refused"
                job["detail"] = job["error"]
        except TransferCancelled:
            finished = True
            job["state"], job["detail"] = "cancelled", "Cancelled"
        except Exception as exc:  # noqa: BLE001
            job["state"] = "failed"
            job["error"] = str(exc)
            job["detail"] = str(exc)
            # Whatever arrived is kept, so Retry carries on from it.
            job["resumable"] = staging_dir.is_dir() and any(staging_dir.rglob("*"))
        finally:
            if finished:
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _peer_get(self, peer, bases, headers, path_qs: str):
        """GET one peer-facing URL, home network first. Returns the response or raises."""
        import requests as _rq
        from .federation import url_candidates

        lan = set(url_candidates(peer.lan_url))
        last = ""
        for base in bases:
            try:
                return _rq.get(base.rstrip("/") + path_qs, headers=headers,
                               timeout=(3 if base in lan else 15, 120),
                               allow_redirects=False)
            except _rq.RequestException as err:
                last = str(err)
        raise ValueError(f"could not reach {peer.name}: {last}" if last
                         else f"could not reach {peer.name}")

    def _peer_manifest(self, peer, bases, headers, game_query: str) -> dict | None:
        """The friend's list of files for one game, or None for an older friend."""
        response = self._peer_get(peer, bases, headers,
                                  f"/api/v1/peer/shelf?manifest=1&{game_query}")
        try:
            body = response.json()
        except ValueError:
            body = None
        finally:
            response.close()
        if response.status_code == 401:
            raise ValueError(f"{peer.name} refused the credential -- they may have "
                             "removed you, or not confirmed you yet")
        if response.status_code != 200:
            raise ValueError((body or {}).get("error") if isinstance(body, dict) and body.get("error")
                             else f"{peer.name} answered HTTP {response.status_code}")
        if isinstance(body, dict) and isinstance(body.get("files"), list):
            return body
        # An older ROMarr ignores `manifest` and answers with its shelf.
        return None

    def _pull_manifest(self, peer, job, bases, headers, manifest: dict,
                       staging_dir: Path, query_prefix: str) -> tuple[Path, str]:
        """Download and check every file a manifest names. Returns what to import."""
        import json as _json
        import requests as _rq
        import shutil
        from urllib.parse import quote
        from .federation import url_candidates
        from .peer_transfer import (MAX_SET_FILES, download_to, safe_folder,
                                    safe_relative, sha256_file)

        _, cancel_set = self._p2p_state()
        plat = ""
        if not job.get("emulator"):
            requested = job["platform"]
            received = resolve(str(manifest.get("platform") or "") or requested)
            if received is None or (requested and received.slug != requested):
                raise ValueError("friend returned an invalid or different platform")
            plat = received.slug
        folder = safe_folder(manifest.get("folder") or "")
        raw_files = manifest.get("files") or []
        if not raw_files or len(raw_files) > MAX_SET_FILES:
            raise ValueError("your friend's ROMarr sent an empty or oversized file list")
        files = []
        seen = set()
        for row in raw_files:
            rel = safe_relative(str((row or {}).get("path") or ""))
            size = int((row or {}).get("size") or 0)
            key = rel.as_posix().casefold()
            if size < 0 or key in seen:
                raise ValueError("your friend's ROMarr sent a malformed file list")
            seen.add(key)
            files.append((rel, size))
        total = sum(size for _, size in files)
        game_root = staging_dir / "game"
        target_root = game_root / folder if folder else game_root
        target_root.mkdir(parents=True, exist_ok=True)
        verified_log = staging_dir / "verified.json"
        try:
            verified = set(_json.loads(verified_log.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            verified = set()
        have = sum(size for rel, size in files if rel.as_posix() in verified)
        free = shutil.disk_usage(staging_dir).free
        if free < (total - have) + 256 * 1024 * 1024:
            raise ValueError(f"not enough free space: this game needs {(total - have) // 1048576} MB "
                             f"and {free // 1048576} MB is free")
        label = folder or files[0][0].name
        with self._lock:
            job["filename"] = label
            job["bytes_total"] = total
        lan = set(url_candidates(peer.lan_url))
        started = time.monotonic()
        done_before = 0
        for index, (rel, size) in enumerate(files, 1):
            target = target_root.joinpath(*rel.parts)
            if not target.resolve().is_relative_to(target_root.resolve()):
                raise ValueError("unsafe file name in the transfer")
            if rel.as_posix() in verified and target.is_file() and target.stat().st_size == size:
                done_before += size
                continue
            file_query = f"{query_prefix}&file={quote(rel.as_posix())}"

            def progress(done, _before=done_before, _name=rel.name, _index=index):
                elapsed = max(0.05, time.monotonic() - started)
                current = _before + done
                job["bytes_done"] = current
                job["speed_bps"] = int(max(0, current - have) / elapsed)
                job["percent"] = round(current * 100.0 / total, 1) if total > 0 else 0.0
                job["detail"] = (f"Downloading {_name} ({current // 1048576} MB"
                                 + (f", file {_index} of {len(files)})" if len(files) > 1 else ")"))

            download_to(_rq.get, peer.addresses(), file_query.replace("?", "?download=1&", 1),
                        headers, target, size,
                        cancelled=lambda: job["id"] in cancel_set, progress=progress,
                        connect_timeout=lambda base: 3 if base in lan else 15)
            response = self._peer_get(peer, peer.addresses(), headers,
                                      file_query.replace("?", "?checksum=1&", 1))
            try:
                theirs = str((response.json() or {}).get("sha256") or "").lower()
            except ValueError:
                theirs = ""
            finally:
                response.close()
            if response.status_code != 200 or len(theirs) != 64:
                raise ValueError(f"{peer.name} could not confirm the checksum of {rel.name}")
            if sha256_file(target) != theirs:
                target.unlink(missing_ok=True)
                raise ValueError(f"{rel.name} arrived damaged or changed on {peer.name}'s "
                                 "server while copying; retry to fetch it again")
            verified.add(rel.as_posix())
            verified_log.write_text(_json.dumps(sorted(verified)), encoding="utf-8")
            done_before += size
        if folder:
            return target_root, plat
        return target_root.joinpath(*files[0][0].parts), plat

    def _pull_single(self, peer, job, bases, headers, staging_dir: Path,
                     romm_file, game_query: str) -> tuple[Path, str]:
        """One file from a RomM friend or an older ROMarr, resumable."""
        import requests as _rq
        from urllib.parse import quote
        from .federation import url_candidates
        from .peer_transfer import download_to

        _, cancel_set = self._p2p_state()
        if romm_file:
            qs = f"/api/roms/{romm_file['id']}/content/{quote(romm_file['filename'], safe='')}"
        else:
            qs = f"/api/v1/peer/shelf?download=1&{game_query}"
        raw = staging_dir / "single.download"
        lan = set(url_candidates(peer.lan_url))
        started = time.monotonic()

        def progress(done):
            elapsed = max(0.05, time.monotonic() - started)
            job["bytes_done"] = done
            job["speed_bps"] = int(done / elapsed)
            total = job.get("bytes_total") or 0
            job["percent"] = round(done * 100.0 / total, 1) if total else 0.0
            job["detail"] = f"Downloading {job.get('filename') or job['title']} ({done // 1048576} MB)"

        meta_file = staging_dir / "single.json"
        headers_seen = download_to(_rq.get, bases, qs, headers, raw, 0,
                                   cancelled=lambda: job["id"] in cancel_set,
                                   progress=progress,
                                   connect_timeout=lambda base: 3 if base in lan else 15)
        import json as _json
        if headers_seen:
            meta_file.write_text(_json.dumps({k: headers_seen.get(k, "") for k in
                                              ("X-ROMarr-Filename", "X-ROMarr-Platform")}),
                                 encoding="utf-8")
        try:
            meta = _json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        raw_name = (romm_file["filename"] if romm_file else
                    meta.get("X-ROMarr-Filename") or f"{job['title']}.bin")
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(raw_name).name).strip(" .") or "game.bin"
        requested = job["platform"]
        received = resolve((meta.get("X-ROMarr-Platform") if not romm_file else "") or requested)
        if received is None or (requested and received.slug != requested):
            raise ValueError("friend returned an invalid or different platform")
        game_dir = staging_dir / "game"
        game_dir.mkdir(parents=True, exist_ok=True)
        dest = game_dir / safe_name
        os.replace(raw, dest)
        job["filename"] = safe_name
        # Refuse loose multi-file disc sheets (.cue/.gdi/.m3u) whose
        # referenced tracks were not transferred, so we never publish an
        # unbootable disc or falsely report `done`.
        if dest.suffix.lower() in (".cue", ".gdi", ".m3u"):
            from .selection import _cue_and_gdi_names, _playlist_names
            raw_sheet = dest.read_text(encoding="utf-8", errors="replace")
            refs = (_playlist_names(raw_sheet) if dest.suffix.lower() == ".m3u"
                    else _cue_and_gdi_names(raw_sheet))
            missing_tracks = [ref for ref in refs if not (game_dir / Path(ref).name).is_file()]
            if missing_tracks or not refs:
                sample = ", ".join(missing_tracks[:3]) if missing_tracks else "track files"
                raise ValueError(
                    f"Incomplete multi-file disc sheet ({dest.suffix}): missing {sample}. "
                    f"Ask your friend to update ROMarr, or convert to .chd/.iso, before P2P transfer.")
        return dest, received.slug

    def netplay_invite(self, peer_id: str, title: str,
                       platform: str = "") -> dict:
        """Offer a friend a game, and report honestly what came back.

        The offer carries the SHA1 of my copy, which is the whole point: a
        title agrees far too easily, and two servers agreeing on a title and
        not the bytes is the failure this exists to prevent.
        """
        peer, why = self._friend(peer_id)
        if peer is None:
            return {"ok": False, "status": "error", "detail": why}

        entry = self.hashes.for_game(title, platform)
        if entry is None:
            return {
                "ok": False, "status": "unhashed",
                "detail": ("ROMarr has not hashed this game yet, so it cannot "
                           "prove which dump you have. Run an audit of "
                           f"{platform or 'this platform'} under Tasks and "
                           "try again."),
            }

        from .playability import LOCAL, routes_for
        in_browser = LOCAL in routes_for(platform or entry.platform).kinds

        offer = {"title": entry.name, "platform": entry.platform,
                 "sha1": entry.sha1, "verified": entry.verified,
                 "host": self.federation.name}

        if peer.kind == "romm":
            try:
                page = self._romm_friend_client(peer).friend_page(limit=100, q=entry.name)
            except (requests.RequestException, ValueError):
                return {"ok": False, "status": "error", "detail": "Could not read RomM for this game"}
            items = page["items"]
            theirs = [self._RommDump(row) for row in items if row.get("sha1")]
            body = self.federation.netplay_answer(offer, theirs)
            if body["status"] in ("missing", "mismatch") and (
                    page["total"] > len(items) or any(not row["sha1"] for row in items)):
                return {"ok": False, "status": "error",
                        "detail": "RomM returned additional or unhashed matches. "
                                  "Could not establish which dump your friend has."}
        else:
            body, err = self._call_friend(peer, "POST",
                                          "/api/v1/peer/netplay",
                                          {"offer": offer})
            if body is None:
                return {"ok": False, "status": "error", "detail": err}

        status = str(body.get("status") or "")
        answer = {
            "ok": status in ("ready", "unverified"),
            "status": status,
            "friend": peer.name,
            "title": entry.name,
            "platform": entry.platform,
            "sha1": entry.sha1,
            "detail": str(body.get("detail") or ""),
        }
        their_sha1 = str(body.get("their_sha1") or "").lower()
        if their_sha1:
            answer["their_sha1"] = their_sha1
        if answer["ok"]:
            answer["room"] = self.federation.netplay_room(peer.peer_id,
                                                          entry.sha1)
            # Say plainly when the match is good but the machine has no
            # in-browser core: agreeing on the bytes does not conjure an
            # emulator, and claiming otherwise would be the same overreach
            # netplay-by-title makes.
            answer["in_browser"] = in_browser
            if not in_browser:
                answer["detail"] = (
                    f"You both have this exact dump, but EmulatorJS has no "
                    f"core for {entry.platform} -- you will need a native "
                    f"emulator that can join a room.")
        return answer

    def stats(self) -> dict:
        """The numbers page: what this install has actually done.

        Everything here is read from state already in memory -- events, the
        wanted list, the shelf metadata -- so the page costs nothing and can
        never stall behind a slow library backend.
        """
        from collections import Counter

        events = list(self.store.events)
        by_kind = Counter(e.kind for e in events)
        imported_by_platform = Counter(
            e.platform for e in events if e.kind == "imported" and e.platform)
        grabbed_by_indexer = Counter(
            e.indexer for e in events if e.kind == "grabbed" and e.indexer)
        meta = self.store.all_game_meta()
        ratings = [int(m["rating"]) for m in meta if m.get("rating")]
        statuses = Counter(m["status"] for m in meta if m.get("status"))
        games, _ = self._count_cache
        split = self.library_split()
        return {
            "version": VERSION,
            "update_available": self._update_check_view()["update_available"],
            "latest_version": self.store.settings.get("_latest_version", ""),
            "uptime_seconds": int(time.monotonic() - self._started),
            "library_games": games,
            # "Games in library" was this page's headline number and it was
            # the sum of two unlike things. It stays, because a stat page
            # that renumbered itself would be its own confusion, but it no
            # longer stands alone: these say how many of those are files
            # here, how many are catalogue rows, and which catalogues.
            "library_on_disk": split["on_disk"],
            "library_catalogued": split["catalogued"],
            "library_sources": split["sources"],
            "wanted": len(self.store.wanted),
            "events": dict(by_kind),
            "imported_by_platform": dict(imported_by_platform.most_common(15)),
            "grabbed_by_indexer": dict(grabbed_by_indexer.most_common(10)),
            "statuses": dict(statuses),
            "rated": len(ratings),
            "average_rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
        }

    # -- 1.30.0: shared cache, stats card, leaderboard, DBI, artwork ------

    def configure_shared_cache(self) -> None:
        """Point the shared cache at the Redis in settings, or at memory (#583)."""
        from . import shared_cache
        settings = self.store.settings
        shared_cache.shared().configure(str(settings.get("redis_url") or ""),
                                        str(settings.get("redis_password") or ""))

    def storage_status(self) -> dict:
        """Where state lives and which cache answers, for the Status page."""
        from . import shared_cache, state_db
        database = getattr(self.store, "database", None)
        return {"state": state_db.describe(database.url if database is not None else None),
                "state_env": state_db.ENV_VAR,
                "cache": shared_cache.shared().status()}

    def stats_summary(self) -> dict:
        """The counts the stats card and the leaderboard show (#582, #585)."""
        from .stats_card import summary
        try:
            journal = self.play_journal().totals()
        except Exception:  # noqa: BLE001 - no journal yet means no hours, not an error
            journal = {}
        return summary(self.stats(), journal, name=self.federation.name)

    def stats_card_svg(self, theme: str = "dark") -> str:
        from .stats_card import render_svg
        return render_svg(self.stats_summary(), theme=theme)

    def peer_stats(self, peer) -> tuple[dict | None, str]:
        """The summary a confirmed friend may see, only when sharing is on."""
        if not self.store.settings.get("share_stats_with_friends"):
            return None, "this server does not share its stats"
        if not getattr(peer, "confirmed", True):
            return None, "this friendship is not confirmed yet"
        card = self.stats_summary()
        card.pop("top_platforms", None)
        return card, ""

    def leaderboard(self, sort: str = "completed") -> dict:
        """This server and each linked friend, ranked (#585).

        Friends are asked in parallel with a short timeout, so one server
        that is off for the night costs a few seconds, not the page. A
        friend that does not share or does not answer is listed without
        numbers rather than left out, so the operator can see why.
        """
        from concurrent.futures import ThreadPoolExecutor
        from .stats_card import leaderboard
        me = dict(self.stats_summary(), shared=True, me=True)
        me.pop("top_platforms", None)
        peers = [p for p in self.federation.peers.values()
                 if getattr(p, "confirmed", False)][:50]

        def ask(peer):
            body, err = self._call_friend(peer, "GET", "/api/v1/peer/shelf?stats=1", timeout=6)
            row = {"name": peer.name, "peer_id": peer.peer_id, "shared": False, "me": False}
            if isinstance(body, dict) and isinstance(body.get("stats"), dict):
                stats = body["stats"]
                for key in ("games", "completed", "playing", "platforms", "imported"):
                    try:
                        row[key] = max(0, int(stats.get(key) or 0))
                    except (TypeError, ValueError):
                        row[key] = 0
                try:
                    row["hours"] = max(0.0, round(float(stats.get("hours") or 0), 1))
                except (TypeError, ValueError):
                    row["hours"] = 0.0
                row["shared"] = True
            else:
                row["note"] = err or "not shared"
            return row

        rows = [me]
        if peers:
            with ThreadPoolExecutor(max_workers=min(8, len(peers))) as pool:
                rows.extend(pool.map(ask, peers))
        return {"sort": sort, "items": leaderboard(rows, sort=sort),
                "sharing": bool(self.store.settings.get("share_stats_with_friends"))}

    def dbi_status(self) -> dict:
        from . import dbi_usb
        return dbi_usb.server().status()

    def dbi_start(self, body) -> dict:
        """Offer Switch files to DBI over USB (#581), confined to the Switch library."""
        from . import dbi_usb
        from .path_guard import confined
        if not isinstance(body, dict):
            raise ValueError("Use a JSON object")
        roots = self._switch_roots()
        platform = str(body.get("platform") or "switch")
        if platform not in roots:
            raise ValueError("platform must be switch or switch-2")
        root = roots[platform]
        names = body.get("files")
        if not isinstance(names, list) or not names:
            raise ValueError("Supply files: a list of NSP, NSZ, XCI or XCZ files in the library")
        paths = []
        for name in names[:500]:
            try:
                path = Path(confined(str(root / str(name)), [str(root)]))
            except ValueError:
                raise PermissionError("that file is outside the Switch library") from None
            if not path.is_file():
                raise ValueError(f"{Path(str(name)).name} does not exist")
            paths.append(path)
        try:
            return dbi_usb.server().start(paths)
        except (ImportError, OSError) as err:
            raise ValueError("USB is not available here: install pyusb and libusb "
                             f"({type(err).__name__})") from None

    def dbi_stop(self) -> dict:
        from . import dbi_usb
        return dbi_usb.server().stop()

    def game_art_svg(self, platform: str, title: str, layout: str,
                     fetch=None) -> str:
        """One game's art at a frontend's size (#584), from its stored cover."""
        from . import art_compose
        title = str(title or "").strip()
        if not title:
            raise ValueError("Supply title")
        if layout not in art_compose.LAYOUTS:
            raise ValueError("layout must be one of " + ", ".join(art_compose.LAYOUTS))
        identity = self._stored_identity(platform, title)
        image = art_compose.cover_bytes(str(identity.get("cover_url") or ""), fetch)
        found = resolve(platform) if platform else None
        label = found.name if found is not None else platform
        return art_compose.compose(identity.get("title") or title, label, layout, image)

    #: One audit at a time; the state the UI polls.
    _audit_state: dict = {}
    _audit_thread = None

    def audit_library(self, platform_slug: str) -> dict:
        """Verify what is already on the shelf, one platform at a time.

        The import path verifies files at the border; this walks files that
        were already there -- hashed against the loaded DATs, so the answer
        is the same three verdicts an import gets: verified, conflicting
        checksums, or unknown (homebrew, translations, a stale DAT). Duplicates
        are reported by HASH, because two byte-identical files are a dupe
        whatever their names, and two different dumps of one game are not.

        One platform per run, in its own thread: hashing a whole 166k-game
        library in one go is a job measured in hours, and an audit that
        blocks the scheduler starves every import while it runs.
        """
        import threading as _threading

        if self._audit_thread is not None and self._audit_thread.is_alive():
            return {"error": "an audit is already running",
                    **self._audit_state}
        platform = resolve(platform_slug)
        if platform is None:
            return {"error": f"unknown platform: {platform_slug!r}"}
        if self.dats is None:
            return {"error": "no DATs loaded -- set the DAT directory under "
                             "Settings -> Media Management first"}

        library_root = self.library
        root = platform_dir(library_root, platform,
                            platform_folders=self.platform_folders())
        state = {"status": "running", "platform": platform.slug,
                 "scanned": 0, "verified": 0, "bad": 0, "unknown": 0,
                 "bad_files": [], "duplicates": [], "archive_skipped": 0,
                 "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        ROMarr._audit_state = state
        dats = self.dats

        def run():
            from .audit_archive import (CHIP_ARCHIVES, EXTERNAL_ARCHIVES, ZIP_ARCHIVES,
                                        archive_file_stamp, audit_external, audit_zip)
            from .dat import (BAD_DUMP, UNKNOWN, VERIFIED, Match, file_hash_variants,
                              hash_file, lookup_hash_variants)
            from .compressatorium import DOLPHIN_CONTAINERS, DOLPHIN_PLATFORMS, verify_dolphin_image
            from .quarantine import raw_sha1
            disc_client = self._disc_match_client(platform.slug)
            seen: dict[tuple[str, int], str] = {}
            verified_archives = {}
            # Replace this platform's hashes rather than accumulating them,
            # so a re-audit after a cleanup does not leave netplay offering
            # dumps that are no longer on disk.
            self.hashes.clear_platform(platform.slug)
            from .libraries import FolderLibrary
            allowed_extensions = {
                ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                for ext in (
                    set(platform.extensions)
                    | set(MANUAL_EXTENSIONS.get(platform.slug, ()))
                    | set(FolderLibrary.ARCHIVES)
                    | ZIP_ARCHIVES
                )
            }
            try:
                files = [p for p in sorted(root.rglob("*"))
                         if p.is_file() and not p.is_symlink()
                         and p.suffix.lower() in allowed_extensions][:50_000]
            except OSError as err:
                state.update(status="failed", error=str(err))
                return
            inspect_archive = not platform.archive_is_the_rom or platform.slug in CHIP_ARCHIVES
            for path in files:
                suffix = path.suffix.lower()
                archive = suffix in ZIP_ARCHIVES or suffix in EXTERNAL_ARCHIVES
                archive_hashes = ()
                skipped = False
                try:
                    before = archive_file_stamp(path.stat())
                    if archive and inspect_archive:
                        digest = hash_file(path)
                        verdict = dats.lookup(**digest) if platform.archive_is_the_rom else Match(UNKNOWN)
                        if verdict.status != VERIFIED:
                            if suffix in ZIP_ARCHIVES:
                                verdict = audit_zip(path, platform, dats)
                                skipped = verdict.status == UNKNOWN and bool(verdict.detail)
                            else:
                                try:
                                    verdict, archive_hashes = audit_external(path, platform, dats)
                                except (OSError, ValueError):
                                    verdict, skipped = Match(UNKNOWN), True
                    else:
                        verdict, digest = lookup_hash_variants(dats, file_hash_variants(path))
                        if (verdict.status != VERIFIED and platform.slug in DOLPHIN_PLATFORMS
                                and suffix in DOLPHIN_CONTAINERS):
                            verdict = verify_dolphin_image(path, dats, disc_client) or verdict
                    after = archive_file_stamp(path.stat())
                except OSError:
                    continue
                if before != after:
                    continue
                state["scanned"] += 1
                if skipped:
                    state["archive_skipped"] += 1
                if verdict.status == VERIFIED:
                    state["verified"] += 1
                elif verdict.status == BAD_DUMP:
                    state["bad"] += 1
                    if len(state["bad_files"]) < 200:
                        state["bad_files"].append({
                            "file": path.relative_to(library_root).as_posix(),
                            "detail": verdict.detail or ""})
                else:
                    state["unknown"] += 1
                sha = (digest or {}).get("sha1", "")
                # Keep the hash. Netplay is decided on bytes, and this walk
                # is the only place ROMarr ever computes them; discarding
                # them here is what left an offer with nothing to carry.
                # DAT verification strips copier headers on some platforms.
                # Quarantine candidates must match every physical byte instead.
                try:
                    raw_sha = digest["sha1"] if archive else raw_sha1(path)
                    final = path.stat()
                    raw_size = final.st_size
                except OSError:
                    continue
                if after != archive_file_stamp(final):
                    continue
                if archive_hashes and verdict.status == VERIFIED:
                    verified_archives[path] = (after, archive_hashes)
                if sha:
                    self.hashes.add(
                        sha, verdict.game or path.stem, platform.slug,
                        verdict.status == VERIFIED,
                        path.relative_to(library_root).as_posix(), physical_sha1=raw_sha)
                key = (raw_sha, raw_size)
                if key in seen:
                    state["duplicates"].append({
                        "file": path.relative_to(library_root).as_posix(),
                        "same_as": seen[key], "sha1": raw_sha,
                        "size": raw_size})
                else:
                    seen[key] = path.relative_to(library_root).as_posix()
            self.hashes.save()
            self._archive_audit_hashes[platform.slug] = verified_archives
            state["status"] = "done"
            state["indexed"] = len(self.hashes)
            state["finished"] = datetime.now(timezone.utc)\
                .isoformat(timespec="seconds")
            log.info("audit of %s: %d scanned, %d verified, %d bad, "
                     "%d unknown, %d duplicate(s); %d dump(s) now known to "
                     "netplay", platform.slug,
                     state["scanned"], state["verified"], state["bad"],
                     state["unknown"], len(state["duplicates"]),
                     len(self.hashes))

        ROMarr._audit_thread = _threading.Thread(
            target=run, name="romarr-audit", daemon=True)
        ROMarr._audit_thread.start()
        return dict(state)

    def duplicate_quarantine_state(self) -> dict:
        from .quarantine import manifests, preview
        audit = dict(self._audit_state or {})
        return {"preview": preview(audit.get("duplicates") or []),
                "manifests": manifests(self.library)}

    def quarantine_duplicates(self, platform_slug: str,
                              candidates: list[dict]) -> dict:
        from .quarantine import quarantine
        state = self._audit_state or {}
        if state.get("status") != "done" or state.get("platform") != platform_slug:
            return {"error": "run a completed audit for this platform first"}
        root = platform_dir(self.library, platform_slug,
                            platform_folders=self.platform_folders())
        if not root.is_dir():
            return {"error": "audited platform directory is unavailable"}
        try:
            return quarantine(self.library, root, candidates,
                              state.get("duplicates") or [])
        except (OSError, ValueError) as err:
            return {"error": str(err)}

    def restore_duplicate(self, manifest_id: str, entry_id: str) -> dict:
        from .quarantine import restore
        try:
            return restore(self.library, manifest_id, entry_id)
        except (OSError, ValueError) as err:
            return {"error": str(err)}

    def _library_rename_target(self, platform_slug: str):
        """Resolve the same routed library and layout for every rename step."""
        configured = getattr(self, "game_libraries", None) or []
        if not configured:
            return Path(self.library).resolve(), "flat", ""
        routed = self.library_for(platform_slug)
        if routed is None:
            raise ValueError("no library is configured for this platform")
        cfg, _backend = routed
        return (self.library_root(cfg).resolve(), self.library_layout(cfg),
                str(cfg.get("id") or ""))

    def _library_rename_folders(self, platform_slug: str) -> dict[str, str]:
        """Return effective `platform_folders` overrides for the routed rename library."""
        configured = getattr(self, "game_libraries", None) or []
        if not configured:
            return self.platform_folders()
        routed = self.library_for(platform_slug)
        if routed is None:
            return self.platform_folders()
        cfg, _backend = routed
        return self.platform_folders(cfg)

    def _library_rename_roots(self) -> list[Path]:
        roots = [Path(self.library)]
        roots.extend(self.library_root(cfg)
                     for cfg, _backend in (getattr(self, "game_libraries", None)
                                           or []))
        previous = getattr(self, "_library_rename_root", None)
        if previous is not None:
            roots.append(Path(previous))
        unique = {}
        for root in roots:
            try:
                resolved = Path(root).resolve()
            except OSError:
                continue
            unique[str(resolved)] = resolved
        return list(unique.values())

    def preview_library_renames(self, platform_slug: str, *,
                                scope: str = "", offset: int = 0) -> dict:
        """Build a DAT-verified, read-only preview in a background thread."""
        import threading as _threading
        from .library_rename import plan, resolve_platform_folder

        active = getattr(self, "_library_rename_thread", None)
        if active is not None and active.is_alive():
            return dict(self._library_rename_state)
        platform = resolve(platform_slug)
        if platform is None:
            return {"error": f"unknown platform: {platform_slug!r}"}
        if (self.dats is None
                or not getattr(self.dats, "dats", None)):
            return {"error": "load DATs under Settings -> Media Management first"}
        try:
            library_root, layout, library_id = self._library_rename_target(platform.slug)
            folders = self._library_rename_folders(platform.slug)
            expected_folder = resolve_platform_folder(platform.slug, folders)
        except (OSError, ValueError) as err:
            return {"error": str(err)}
        dats = self.dats
        state = {"status": "running", "platform": platform.slug,
                 "folder": expected_folder,
                 "library_id": library_id, "layout": layout,
                 "scanned": 0, "entries": []}
        self._library_rename_root = library_root
        self._library_rename_state = state

        def run():
            try:
                kwargs = {"platform_folders": folders} if folders else {}
                state.update(plan(library_root, platform.slug, dats,
                                   scope=scope, offset=offset, layout=layout,
                                   **kwargs))
            except (OSError, ValueError) as err:
                state.update(status="failed", error=str(err))

        self._library_rename_thread = _threading.Thread(
            target=run, name="romarr-library-rename-preview", daemon=True)
        self._library_rename_thread.start()
        return dict(state)

    def library_rename_state(self) -> dict:
        from .library_rename import manifests
        all_manifests = []
        for root in self._library_rename_roots():
            all_manifests.extend(manifests(root))
        all_manifests.sort(
            key=lambda item: str(item.get("created_at") or
                                 item.get("timestamp") or ""), reverse=True)
        return {"preview": dict(getattr(self, "_library_rename_state", {}) or
                                {"status": "never run"}),
                "manifests": all_manifests[:10]}

    def apply_library_renames(self, platform_slug: str,
                              files: list[str]) -> dict:
        import uuid as _uuid
        from .library_rename import apply, manifest_for, resolve_platform_folder
        state = getattr(self, "_library_rename_state", {}) or {}
        if state.get("status") != "done" or state.get("platform") != platform_slug:
            return {"error": "run a completed preview for this platform first"}
        preview_root = getattr(self, "_library_rename_root", None)
        if preview_root is None:
            return {"error": "library path changed since preview; run a new preview"}
        manifest_id = _uuid.uuid4().hex
        try:
            current_root, current_layout, current_id = self._library_rename_target(platform_slug)
            current_folders = self._library_rename_folders(platform_slug)
            current_folder = resolve_platform_folder(platform_slug, current_folders)
            if (current_root != Path(preview_root).resolve()
                    or current_layout != state.get("layout", "flat")
                    or current_id != state.get("library_id", "")
                    or current_folder != state.get("folder", current_folder)):
                return {"error": "library route, folder, or layout changed since preview; run a new preview"}
            apply_kwargs = ({"platform_folders": current_folders}
                            if current_folders else {})
            result = apply(preview_root, platform_slug, files,
                           state.get("entries") or [], manifest_id=manifest_id,
                           **apply_kwargs)
            self.hashes.move_paths({
                entry["original"]: entry["target"]
                for entry in result.get("entries", [])
                if entry.get("status") == "moved"},
                root=preview_root)
            self._library_rename_state = {
                "status": "applied", "platform": platform_slug,
                "folder": current_folder,
                "library_id": current_id, "layout": current_layout,
                "entries": result.get("entries", [])}
            ROMarr._audit_state = {
                "status": "stale", "platform": platform_slug,
                "error": "The library changed; run Audit again to refresh it."}
            return result
        except (OSError, ValueError) as err:
            partial = manifest_for(preview_root, manifest_id)
            moved = [entry for entry in (partial or {}).get("entries", [])
                     if entry.get("status") == "moved"]
            if moved:
                self.hashes.move_paths({
                    entry["original"]: entry["target"] for entry in moved},
                    root=preview_root)
                self._library_rename_state = {
                    "status": "failed", "platform": platform_slug,
                    "error": str(err), "entries": moved}
                ROMarr._audit_state = {
                    "status": "stale", "platform": platform_slug,
                    "error": "The library changed; run Audit again to refresh it."}
                return {"error": str(err), "manifest_id": manifest_id,
                        "entries": moved}
            return {"error": str(err)}

    def rollback_library_renames(self, manifest_id: str) -> dict:
        from .library_rename import rollback, manifest_for, ROOT_NAME
        matches = []
        for root in self._library_rename_roots():
            path = root / ROOT_NAME / f"manifest-{manifest_id}.json"
            if path.is_file() and not path.is_symlink():
                matches.append(root)
        if len(matches) != 1:
            return {"error": "rename journal is unavailable or ambiguous"}
        library_root = matches[0]
        journal = manifest_for(library_root, manifest_id) or {}
        platform_slug = str(journal.get("platform") or "")
        try:
            result = rollback(library_root, manifest_id)
            restored = [entry for entry in result.get("entries", [])
                        if entry.get("status") == "rolled_back"]
            self.hashes.move_paths({
                entry["target"]: entry["original"] for entry in restored},
                root=library_root)
            self._library_rename_state = {
                "status": "rolled_back", "entries": result.get("entries", [])}
            if restored:
                ROMarr._audit_state = {
                    "status": "stale",
                    "platform": platform_slug,
                    "error": "The library changed; run Audit again to refresh it."}
            return result
        except (OSError, ValueError) as err:
            partial = manifest_for(library_root, manifest_id)
            restored = [entry for entry in (partial or {}).get("entries", [])
                        if entry.get("status") == "rolled_back"]
            if restored:
                self.hashes.move_paths({
                    entry["target"]: entry["original"] for entry in restored},
                    root=library_root)
                self._library_rename_state = {
                    "status": "failed", "error": str(err), "entries": restored}
                ROMarr._audit_state = {
                    "status": "stale",
                    "platform": (partial or {}).get("platform", ""),
                    "error": "The library changed; run Audit again to refresh it."}
                return {"error": str(err), "entries": restored}
            return {"error": str(err)}

    def search_missing(self, *, auto: bool = False) -> dict:
        """Retry Wanted, the way *arr's missing search does.

        Manual (the Tasks page button) searches everything: pressing the
        button is consent. The scheduled sweep honours each item's backoff,
        so a title that has failed for months is retried weekly rather than
        on every sweep -- hammering indexers for games that were not there
        this morning is how trackers hand out bans.
        """
        searched = grabbed_count = skipped = skipped_in_flight = 0
        for item in list(self.store.wanted):
            if not item.monitored:
                skipped += 1
                continue
            if auto and not next_search_due(item.attempts, item.searched_at):
                skipped += 1
                continue
            result = (self._automatic_request(item.game, item.platform)
                      if auto else self.request(item.game, item.platform))
            if auto and result.get("skipped"):
                skipped_in_flight += 1
                continue
            searched += 1
            if auto:
                self.store.mark_searched(item.game, item.platform)
            if result.get("ok"):
                grabbed_count += 1
        message = f"Searched {searched}, grabbed {grabbed_count}"
        if skipped:
            message += f", {skipped} waiting out backoff"
        if skipped_in_flight:
            message += f", {skipped_in_flight} already downloading"
        return {"searched": searched, "grabbed": grabbed_count,
                "skipped": skipped, "skipped_in_flight": skipped_in_flight,
                "message": message}

    def rss_sync(self) -> str:
        """Watch what is new instead of asking again for everything.

        Torznab's convention: a search with no query is the indexer's latest
        releases -- its RSS feed. Every feed item is thrown at the same
        scorer a real search uses, per wanted title, so RSS can never grab
        something a search would have refused. This is what closes the gap
        between missing-search sweeps: a release that appears an hour after
        you asked is grabbed within the hour, not at the next sweep.
        """
        if not self.store.wanted:
            return "nothing wanted, nothing to match"
        wanted = [w for w in self.store.wanted if w.monitored]
        if not wanted:
            return "nothing monitored, nothing to match"
        releases, sources = [], 0
        candidates: list[tuple[str, object]] = []
        if self.prowlarr._config.base_url:
            candidates.append(("prowlarr", self.prowlarr))
        candidates += [(getattr(i, "name", "indexer"), i)
                       for i in getattr(self, "indexers", [])]
        for label, source in candidates:
            try:
                releases += source.search("", limit=100)
                sources += 1
            except Exception as err:
                log.warning("%s feed read failed: %s", label,
                            err.__class__.__name__)
        # Automatic FitGirl & DODI Repacks RSS subscription: when the `repacks`
        # plugin is installed/enabled and a PC (`win`) title is monitored, poll
        # its subscribed RSS feeds (`fitgirl-repacks.site/feed/` and
        # `dodi-repacks.site/feed/`) alongside Torznab/Newznab feeds.
        if any((resolve(w.platform) and resolve(w.platform).slug == "win") for w in wanted):
            searchable = hub.searchable_plugins()
            if "repacks" in searchable and (self._hub_enabled() or self._repacks_search_ready(searchable)):
                try:
                    releases += self._hub_releases("latest", resolve("win"), only="repacks")
                    sources += 1
                except Exception as err:
                    log.warning("repacks rss feed read failed: %s", err.__class__.__name__)
        if not sources:
            return "no indexer could be read"
        grabbed_count = skipped_in_flight = 0
        for item in wanted:
            platform = resolve(item.platform)
            if platform is None:
                continue
            pick = best_release(releases, item.game, platform,
                               profile=self.profile_for(platform), blocklist=self.blocklist,
                               parts=(self._request_parts(item.game, platform, item.parts)
                                      if item.parts else None),
                               preferred_group=item.preferred_group or "",
                               dat_entry=self._dat_entry_for(platform))
            if pick is None or not pick.download_url:
                continue
            result = self._automatic_grab(pick, item.game, platform.slug)
            if result.get("skipped"):
                skipped_in_flight += 1
            elif result.get("ok"):
                grabbed_count += 1
        suffix = (f", skipped {skipped_in_flight} already downloading"
                  if skipped_in_flight else "")
        return (f"{len(releases)} feed item(s) from {sources} source(s), "
                f"grabbed {grabbed_count}{suffix}")

    #: Where release news comes from. Only ever read, never written to.
    RELEASES_URL = "https://api.github.com/repos/BlizzHacker/romarr/releases/latest"

    def reload_oidc(self) -> None:
        """(Re)build the OIDC client from stored settings + environment.

        Called at startup and after any settings save that touches an oidc_*
        key, so the login button appears the moment the configuration is
        complete -- no restart, same contract as every other live setting.
        """
        from .oidc import client_from_settings
        self.oidc = client_from_settings(self.store.settings, self._env)
        if self.oidc is not None:
            problems = self.oidc.problems()
            if problems:
                log.warning("OIDC is configured but incomplete: %s",
                            "; ".join(problems))
                self.oidc = None
            else:
                log.info("OIDC sign-in enabled via %s", self.oidc.issuer)

    def oidc_status(self) -> dict:
        """What the login page and Settings need to know about OIDC. No
        secrets: the button label and whether a client secret is set, never
        the secret."""
        if self.oidc is None:
            return {"enabled": False}
        return {
            "enabled": True,
            "display_name": self.oidc.display_name,
            "issuer": self.oidc.issuer,
            "client_id": self.oidc.client_id,
            "has_secret": bool(self.oidc.client_secret),
            "required_group": self.oidc.required_group,
            "verify_signature": self.oidc.verify_signature,
        }

    def oidc_redirect_uri(self, request_host: str,
                          forwarded_proto: str = "") -> str:
        """The callback URL registered with the IdP.

        public_url wins when set -- that is the address the IdP was told
        about, and a request Host behind a proxy may be the internal one. The
        Host header is the fallback for an install that never set public_url
        and is reached directly; there, X-Forwarded-Proto from a proxy (or
        https as the safe default -- a wrong guess is visible as a
        redirect_uri mismatch at the IdP, not a silent failure) picks the
        scheme.
        """
        base = str(self.store.settings.get("public_url") or "").rstrip("/")
        if not base and request_host:
            scheme = str(forwarded_proto or "").strip().lower() or "https"
            if scheme not in ("http", "https"):
                scheme = "https"
            base = f"{scheme}://{request_host}"
        return f"{base}/oidc/callback" if base else "/oidc/callback"

    def _record_update_check(self, state: str, reason: str, *,
                             checked_channel: str, latest: str = "",
                             error: str = "", checked_revision: str = "",
                             latest_revision: str = "", request_id: str = "",
                             build_date: str = "", installed_build_date: str = "") -> None:
        """Persist one completed check without erasing the last good comparison.

        The legacy Boolean is cleared for unknown/error outcomes, rather than
        presenting a cached availability flag as a new successful check.
        """
        def normalise_date(value: str) -> str:
            try:
                return date.fromisoformat(value[:10]).isoformat() if isinstance(value, str) else ""
            except ValueError:
                return ""

        def normalise_timestamp(value: str) -> str:
            if not isinstance(value, str) or "T" not in value:
                return ""
            try:
                stamp = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
                return stamp.astimezone(timezone.utc).isoformat(timespec="seconds") if stamp.tzinfo else ""
            except (ValueError, OverflowError):
                return ""

        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            settings = self.store.settings
            settings["_update_state"] = state
            settings["_update_reason"] = reason
            settings["_update_last_attempt"] = stamp
            settings["_update_error"] = (
                github_metadata.GitHubMetadataRateLimited.status_message
                if reason == "rate_limited" else error)
            settings["_update_checked_version"] = VERSION
            settings["_update_checked_channel"] = checked_channel
            settings["_update_checked_revision"] = (
                checked_revision if checked_channel == "nightly" else "")
            if latest_revision and state in ("available", "current"):
                settings["_update_latest_revision"] = latest_revision
            settings["_update_available"] = state == "available"
            if latest:
                settings["_latest_version"] = latest
            if state in ("current", "available"):
                settings["_update_last_success"] = stamp
                settings["_update_last_success_id"] = uuid.uuid4().hex
                settings["_update_last_success_request_id"] = request_id
                settings["_update_last_success_channel"] = checked_channel
                settings["_update_last_success_version"] = latest
                build_at = normalise_timestamp(build_date)
                installed_at = normalise_timestamp(installed_build_date)
                settings["_update_last_success_build_at"] = build_at
                settings["_update_last_success_installed_build_at"] = installed_at
                settings["_update_last_success_build_date"] = build_at[:10] or normalise_date(build_date)
                settings["_update_last_success_installed_build_date"] = installed_at[:10] or normalise_date(installed_build_date)
                settings["_update_last_success_running_version"] = VERSION
                settings["_update_last_success_running_revision"] = checked_revision
            self.store.save()

    def _installed_update_channel(self) -> str | None:
        """Route checks from the running build, including versioned native packages."""
        from . import nightly

        build = get_build_info(VERSION)
        if build.get("type") == "release":
            return release_controls.stage(str(build.get("source_ref", "")).removeprefix("refs/tags/"))
        if build.get("type") == "development":
            return "nightly" if nightly.running_main_revision(build) else None
        if self._installed_release_channel:
            return self._installed_release_channel
        return "nightly" if self._nightly_git_start_revision else None

    def _effective_update_channel(self, settings: dict) -> str:
        """Use a saved channel only when the build has no managed release channel."""
        return self._installed_update_channel() or str(settings.get("update_channel") or "stable").lower()

    def _update_check_view(self) -> dict:
        """Snapshot the check verdict; invalidate it after a build/channel change."""
        with self._lock:
            settings = dict(self.store.settings)
            in_progress = self._update_check_lock.locked()
        return self._update_check_from_settings(settings, in_progress=in_progress)

    def _update_check_from_settings(self, settings: dict, *, in_progress: bool) -> dict:
        """Read a settings snapshot, or live settings while the caller holds _lock."""
        installed_channel = self._installed_update_channel()
        channel = installed_channel or str(settings.get("update_channel") or "stable").lower()
        state = str(settings.get("_update_state") or "never_checked")
        reason = str(settings.get("_update_reason") or "not_checked")
        running_revision = ""
        if channel == "nightly":
            from . import nightly, selfupdate
            running_revision = nightly.running_main_revision(
                get_build_info(VERSION), selfupdate.detect(),
                startup_git_revision=self._nightly_git_start_revision)
        if state not in ("never_checked", "available", "current", "unknown", "error"):
            state, reason = "unknown", "invalid_saved_status"
        elif state != "never_checked" and (
                settings.get("_update_checked_version") != VERSION
                or settings.get("_update_checked_channel") != channel):
            state, reason = "unknown", "build_or_channel_changed"
        elif state in ("available", "current") and channel == "nightly" and (
                not running_revision
                or settings.get("_update_checked_revision") != running_revision):
            state, reason = "unknown", "nightly_build_changed"
        elif state in ("available", "current") and channel != "nightly" and not (
                release_controls.version_key(release_controls.installed_release_version(VERSION))
                if channel in ("alpha", "beta", "rc") else _comparable_version(VERSION)):
            state, reason = "unknown", "running_version_unknown"
        elif state in ("available", "current") and channel != "nightly" and (
                get_build_info(VERSION).get("type") == "development"):
            state, reason = "unknown", "development_build"
        success_id = settings.get("_update_last_success_id") or ""
        installed_date_matches = (
            settings.get("_update_last_success_channel") == channel
            and settings.get("_update_last_success_running_version") == VERSION
            and (channel != "nightly" or (running_revision
                 and settings.get("_update_last_success_running_revision") == running_revision)))
        last_error = ""
        if state == "error":
            last_error = (github_metadata.GitHubMetadataRateLimited.status_message
                          if reason == "rate_limited" else settings.get("_update_error") or "")
        return {
            "state": state,
            "reason": reason,
            "channel": channel,
            "channel_managed": bool(installed_channel),
            "last_attempt_at": settings.get("_update_last_attempt") or "",
            "last_success_at": settings.get("_update_last_success") or "",
            "last_success_id": success_id,
            "last_success_request_id": settings.get("_update_last_success_request_id") or "",
            "apply_check_consumed": bool(success_id and success_id == settings.get("_update_consumed_check_id")),
            "last_success_channel": settings.get("_update_last_success_channel") or "",
            "last_success_version": settings.get("_update_last_success_version") or "",
            "last_success_build_date": settings.get("_update_last_success_build_date") or "",
            "last_success_build_at": settings.get("_update_last_success_build_at") or "",
            "installed_build_date": (settings.get("_update_last_success_installed_build_date") or ""
                                     if installed_date_matches else ""),
            "installed_build_at": (settings.get("_update_last_success_installed_build_at") or ""
                                   if installed_date_matches else ""),
            "last_error": last_error,
            "latest_version": settings.get("_latest_version") or "",
            "running_revision": running_revision,
            "latest_revision": (
                settings.get("_update_latest_revision") or ""
                if channel == "nightly" and state in ("current", "available") else ""),
            "update_available": state == "available",
            "in_progress": in_progress,
        }

    def _scheduled_update_check(self) -> str:
        """Retry after contention or a GitHub cooldown before the next daily check."""
        result = self.check_update()
        if result.get("busy"):
            raise RetryJobSoon(result["message"])
        if result.get("retry_after"):
            raise RetryJobSoon(github_metadata.GitHubMetadataRateLimited.status_message,
                               delay=result["retry_after"])
        return result["message"]

    def check_update(self, *, manual: bool = False, request_id: str = "") -> dict:
        """Check release tags or verified Nightly ancestry without stale writes.

        A Nightly check is always informational, including scheduled checks.
        Only the existing stable scheduled path may notify or apply.
        The optional request ID correlates the reply to a browser action.
        """

        # A scheduled daily sweep must not be skipped because a manual check
        # already owns the request; wait for it and perform scheduled actions.
        # Manual callers return busy immediately rather than block the UI.
        if not self._update_check_lock.acquire(blocking=not manual):
            return {"ok": False, "busy": True, "update_available": False,
                    "message": "an update check is already in progress"}
        try:
            with self._lock:
                if not manual and not self.store.settings.get("update_check", True):
                    return {"ok": True, "state": "skipped", "reason": "update_check_disabled",
                            "update_available": False, "message": "Daily update checks are off"}
                channel = self._effective_update_channel(self.store.settings)
            build = get_build_info(VERSION)
            if build.get("type") == "development" and str(build.get("source_ref", "")).startswith("refs/pull/"):
                self._record_update_check("unknown", "pull_request_preview",
                                          checked_channel=channel, request_id=request_id)
                preview_status = {"ok": True, "state": "unknown", "reason": "pull_request_preview",
                                  "indeterminate": True, "update_available": False}
                if not manual:
                    return {**preview_status, "message": "This is a pull request preview. Choose an official build separately."}

                # A manual channel lookup can describe an official build without
                # treating it as an update to the installed preview.
                try:
                    if channel == "nightly":
                        from . import lxc_update
                        tag = lxc_update.find_target(channel).tag
                    else:
                        releases = release_controls.releases(channel)
                        tag = releases[0]["tag"] if releases else None
                except ValueError as exc:
                    return {**preview_status, "ok": False, "message": str(exc)}
                with self._lock:
                    if self._effective_update_channel(self.store.settings) != channel:
                        return {**preview_status, "ok": False, "message": "Channel changed during the check. Try again."}
                if tag is None:
                    channel_name = {"rc": "Release candidate"}.get(channel, channel.title())
                    return {**preview_status, "message": f"No {channel_name} build is available."}
                message = (tag + " is available." if channel == "stable" else "New build available.")
                return {**preview_status, "message": message}
            if channel == "nightly":
                from . import nightly, selfupdate
                running = nightly.running_main_revision(
                    build, selfupdate.detect(),
                    startup_git_revision=self._nightly_git_start_revision)
                if not running:
                    self._record_update_check("unknown", "nightly_build_unverified",
                                              checked_channel=channel)
                    return {"ok": True, "state": "unknown", "reason": "nightly_build_unverified",
                            "indeterminate": True, "update_available": False,
                            "message": "Cannot verify this build as official main. No update comparison was performed."}
                headers = {"Accept": "application/vnd.github+json"}
                token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                verdict = nightly.compare_main_revision(running, github_metadata.request_response, headers)
                state, reason = verdict["state"], verdict["reason"]
                if verdict.get("error"):
                    log.warning("Nightly update check failed: %s (%s)", verdict["error"], reason)
                public_error = ("Update check failed" if reason == "request_failed"
                                else verdict.get("error", ""))
                latest_date = verdict.get("build_date", "")
                installed_date = verdict.get("installed_build_date", "") or build.get("source_committed_at", "")
                if state == "current":
                    if not latest_date and not installed_date:
                        installed_date = nightly.exact_commit_date(
                            running, github_metadata.request_response, headers)
                    latest_date = latest_date or installed_date
                    installed_date = installed_date or latest_date
                with self._lock:
                    active = self._effective_update_channel(self.store.settings)
                if (active != channel or running != nightly.running_main_revision(
                        get_build_info(VERSION), selfupdate.detect(),
                        startup_git_revision=self._nightly_git_start_revision)):
                    self._record_update_check(
                        "unknown", "channel_or_build_changed_during_check",
                        checked_channel=channel, checked_revision=running)
                    return {"ok": True, "state": "unknown",
                            "reason": "channel_or_build_changed_during_check",
                            "indeterminate": True, "update_available": False,
                            "message": "build or channel changed during the Nightly check; no action taken"}
                self._record_update_check(
                    state, reason, checked_channel=channel,
                    checked_revision=running,
                    latest_revision=verdict.get("latest_revision", ""),
                    error=public_error, request_id=request_id,
                    build_date=latest_date,
                    installed_build_date=installed_date)
                message = ("new Nightly available" if state == "available" else
                           "Nightly is up to date" if state == "current" else
                           public_error or "could not verify Nightly update availability")
                result = {"ok": state != "error", "state": state, "reason": reason,
                          "indeterminate": state not in ("available", "current"),
                          "latest_revision": verdict.get("latest_revision", ""),
                          "update_available": state == "available",
                          "message": message}
                if "retry_after" in verdict:
                    result["retry_after"] = verdict["retry_after"]
                return result
            if channel in ("alpha", "beta", "rc"):
                return release_controls.check_channel(self, channel, VERSION, request_id=request_id)
            if channel != "stable":
                self._record_update_check("unknown", "unsupported_update_channel",
                                          checked_channel=channel)
                return {"ok": True, "state": "unknown", "indeterminate": True,
                        "update_available": False,
                        "message": f"unknown update channel {channel!r}; no check was made"}

            def failed(reason: str, message: str) -> dict:
                """Record a failed attempt while retaining the last good release."""
                self._record_update_check("error", reason,
                                          checked_channel=channel,
                                          error=message)
                return {"ok": False, "state": "error", "reason": reason,
                        "update_available": False, "message": message}

            headers = {"Accept": "application/vnd.github+json"}
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                response = github_metadata.request_response(self.RELEASES_URL, timeout=10,
                                         headers=headers)
                if response.status_code == 403:
                    return failed("request_denied", "github.com denied the update check (HTTP 403)")
                response.raise_for_status()
                body = response.json()
            except github_metadata.GitHubMetadataBusy:
                raise
            except github_metadata.GitHubMetadataRateLimited as err:
                return {**failed("rate_limited", str(err)), "retry_after": err.retry_after}
            except github_metadata.GitHubMetadataError as err:
                if err.reason == "request_denied":
                    return failed("request_denied", str(err))
                return failed("request_failed", str(err))
            except Exception as err:
                return failed("request_failed", str(release_controls._github_failure(
                    "/releases/latest", release_controls.REPO, type(err).__name__)))

            if not isinstance(body, dict):
                return failed("invalid_response", str(release_controls._github_failure(
                    "/releases/latest", release_controls.REPO, "invalid_response", response)))
            latest = str(body.get("tag_name") or "").lstrip("vV")
            url = str(body.get("html_url") or "")
            if not _comparable_version(latest) or release_controls.stage(latest) != "stable":
                return failed("invalid_release", str(release_controls._github_failure(
                    "/releases/latest", release_controls.REPO, "invalid_release", response)))

            with self._lock:
                active_channel = self._effective_update_channel(self.store.settings)
            if active_channel != channel:
                self._record_update_check("unknown", "channel_changed_during_check",
                                          latest=latest, checked_channel=channel)
                return {"ok": True, "state": "unknown", "latest": latest,
                        "indeterminate": True, "update_available": False,
                        "message": "update channel changed during the check; no action taken"}
            development = get_build_info(VERSION).get("type") == "development"
            if not _comparable_version(VERSION) or development:
                reason = ("development_build" if development
                          else "running_version_unknown")
                self._record_update_check("unknown", reason,
                                          latest=latest, checked_channel=channel)
                message = (f"Latest stable release: {latest}. You’re running a development build." if development else
                           f"latest is {latest}; this build does not know its "
                           "own version, so it cannot say whether it is "
                           "behind, and nothing was changed")
                return {"ok": True, "state": "unknown", "latest": latest,
                        "indeterminate": True, "update_available": False,
                        "message": message}

            newer = compare_key(latest) > compare_key(VERSION)
            state = "available" if newer else "current"
            self._record_update_check(state, "stable_release_version",
                                      latest=latest, checked_channel=channel, request_id=request_id,
                                      build_date=body.get("published_at") or "")

            if newer and not manual:
                with self._lock:
                    # Disabled scheduled checks must not send notifications
                    # or consume the one-per-version notification marker.
                    should_notify = (
                        self._effective_update_channel(self.store.settings) == channel
                        and self.store.settings.get("update_check", True)
                        and self.store.settings.get("_update_notified") != latest)
                    if should_notify:
                        self.store.settings["_update_notified"] = latest
                        self.store.save()
                if should_notify:
                    self.notify(update_available(VERSION, latest, url))

                if (self.store.settings.get("update_check", True)
                        and self.store.settings.get("auto_update", False)):
                    applied = self.apply_update(expected_channel=channel,
                                                expected_release=latest)
                    if applied.get("ok"):
                        return {"ok": True, "state": state, "latest": latest,
                                "update_available": True,
                                "message": applied["message"]}
                    return {"ok": True, "state": state, "latest": latest,
                            "update_available": True,
                            "message": (f"{latest} is available; auto-update did "
                                        f"not run: {applied.get('error', '')}")}

            message = (f"{latest} is available (running {VERSION})" if newer
                       else f"up to date ({VERSION})")
            return {"ok": True, "state": state, "latest": latest,
                    "update_available": newer, "message": message}
        except github_metadata.GitHubMetadataBusy as err:
            return {"ok": False, "busy": True, "update_available": False, "message": str(err)}
        finally:
            self._update_check_lock.release()

    def run_preview_request(self, body: dict, *, restore: bool = False,
                            request_id: str = "", guard: str = "") -> dict:
        """Admit a pinned preview request once, then track it through reservation."""
        if request_id and not re.fullmatch(r"[0-9a-f]{32}", request_id):
            raise ValueError("Invalid preview request ID")
        if request_id or guard:
            if not request_id or not re.fullmatch(r"[0-9a-f]{32}", guard):
                raise ValueError("A preview request ID requires a valid preview request guard")
        with ExitStack() as admission:
            with self._lock:
                if request_id and request_id == self._last_preview_request_id:
                    return {"ok": False, "error": "This preview request was already processed. Check update status."}
                if guard and guard != self._preview_request_guard:
                    return {"ok": False, "error": "The preview status changed before ROMarr could continue."}
                if not self._preview_request_lock.acquire(blocking=False):
                    return {"ok": False, "busy": True, "error": "A preview request is still running"}
                if not admission.enter_context(hub.plugin_update_guard()):
                    self._preview_request_lock.release()
                    return {"ok": False, "busy": True, "error": "A plugin update is still running"}
                self._preview_request_guard = uuid.uuid4().hex
            try:
                action = release_controls.restore_preview if restore else release_controls.apply_pr
                return action(self, body)
            finally:
                with self._lock:
                    if request_id:
                        self._last_preview_request_id = request_id
                    self._preview_request_lock.release()

    def check_lxc_channel(self, channel, check_id=None):
        """Check a channel without changing installed identity or saved preferences."""
        from . import lxc_update

        if not lxc_update.supported(self.store.path):
            raise ValueError("This installation does not support LXC channel switching.")
        if not isinstance(channel, str):
            raise ValueError("Choose a supported release channel.")
        if not self._update_check_lock.acquire(blocking=False):
            raise ValueError("An update check is already in progress.")
        try:
            if lxc_update.reserved() is not False:
                raise ValueError("An LXC update is running or its status cannot be verified.")
            checked_tag = None
            if check_id is not None:
                with self._lock:
                    check = self._update_check_from_settings(self.store.settings, in_progress=False)
                candidate = check["latest_version"]
                if (not check_id or check_id != check["last_success_id"]
                        or check["state"] != "available" or check["apply_check_consumed"]
                        or not check["channel_managed"] or check["channel"] == "nightly"
                        or release_controls.stage(candidate) != channel):
                    raise ValueError("The available update changed. Check again before installing.")
                checked_tag = "v" + candidate.removeprefix("v")
            target, build_date = (lxc_update.find_target_details(channel) if checked_tag is None
                                  else lxc_update.find_target_details(channel, checked_tag=checked_tag))
            receipt = uuid.uuid4().hex
            expires_in = 300
            with self._lock:
                self._lxc_update_offer = (receipt, target, time.monotonic() + expires_in)
            return {"ok": True, "receipt": receipt, "channel": channel,
                    "tag": target.tag, "revision": target.revision, "label": target.label,
                    "date": build_date[:10], "build_at": build_date if "T" in build_date else "",
                    "expires_in": expires_in}
        finally:
            self._update_check_lock.release()

    def apply_lxc_channel(self, body):
        """Consume a fresh matching receipt only after explicit confirmation."""
        from . import lxc_update, selfupdate

        if not lxc_update.supported(self.store.path):
            raise ValueError("This installation does not support LXC channel switching.")
        transfers, _ = self._p2p_state()
        with self._lock, hub.plugin_update_guard() as plugins_idle:
            if (not plugins_idle or self._preview_request_lock.locked()
                    or self._update_check_lock.locked()):
                raise ValueError("Another update action is in progress.")
            offer = self._lxc_update_offer
            if not offer or offer[2] <= time.monotonic() or body.get("receipt") != offer[0]:
                raise ValueError("Run Check now again before installing.")
            target = offer[1]
            if (body.get("confirm") is not True or body.get("channel") != target.channel
                    or body.get("revision") != target.revision or body.get("tag") != target.tag):
                raise ValueError("Confirm the exact build returned by the channel check.")
            if selfupdate.queue_busy(self.queue) or any(
                    transfer["state"] in ("queued", "downloading", "importing")
                    for transfer in transfers):
                raise ValueError("Wait for downloads and imports to finish, then try again.")
            if lxc_update.reserved() is not False:
                raise ValueError("An LXC update is running or its status cannot be verified.")
            self._lxc_update_offer = None
            try:
                lxc_update.launch(target, attempt_id=offer[0])
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                log.warning("LXC update launch failed (%s)", type(exc).__name__)
                raise
            return {"ok": True, "message": "Installing " + target.label + ". ROMarr will restart."}

    def _scheduled_plugin_update_check(self) -> str:
        """Retry the daily check after contention with another plugin operation."""
        result = hub.check_plugin_updates()
        if result.get("busy"):
            raise RetryJobSoon(result["message"])
        return result["message"]

    def update_plugins(self, *, request_id=None, verified_offers=None) -> dict:
        """Admit plugin writes only when no ROMarr worker can restart the service."""
        from . import lxc_update, selfupdate

        def updater_reserved():
            return (lxc_update.reserved() if lxc_update.supported(self.store.path)
                    else selfupdate.worker_reserved(selfupdate.detect()))

        if verified_offers is not None:
            return hub.update_plugins(updater_reserved=updater_reserved, request_id=request_id,
                                      verified_offers=verified_offers)
        if request_id:
            return hub.update_plugins(updater_reserved=updater_reserved, request_id=request_id)
        return hub.update_plugins(updater_reserved=updater_reserved)

    def apply_update(self, *, expected_channel: str = "",
                     expected_release: str = "", displayed_target: dict | None = None) -> dict:
        """Launch the checked update, validating any caller's target under the launch lock."""
        from . import selfupdate

        env = selfupdate.detect()
        if env.kind == "docker":
            return selfupdate.docker_guidance()
        if not env.can_apply:
            return {"ok": False, "error": env.detail}
        with self._lock, hub.plugin_update_guard() as plugin_idle:
            if not plugin_idle:
                return {"ok": False, "busy": True, "error": "A plugin update is still running"}
            if self._preview_request_lock.locked():
                return {"ok": False, "busy": True, "error": "A preview request is still running"}
            channel = self._effective_update_channel(self.store.settings)
            revision = ""
            check_id = None
            if channel not in release_controls.CHANNELS:
                return {"ok": False, "error": f"unknown update channel {channel!r}"}
            build = get_build_info(VERSION)
            if (release_controls.active_preview(env)
                    or (build.get("type") == "development"
                        and str(build.get("source_ref", "")).startswith("refs/pull/"))):
                return {"ok": False, "stale": True,
                        "error": "A pull request preview is active. Restore your previous build before installing an update."}
            if displayed_target is not None:
                if not isinstance(displayed_target, dict):
                    return {"ok": False, "error": "Invalid update target"}
                check = self._update_check_from_settings(
                    self.store.settings, in_progress=self._update_check_lock.locked())
                candidate = check["latest_revision"] if channel == "nightly" else check["latest_version"]
                if (check["state"] != "available" or check["in_progress"]
                        or not candidate or displayed_target.get("channel") != channel
                        or displayed_target.get("candidate") != candidate):
                    return {"ok": False, "stale": True,
                            "error": "The available update changed. Check again before installing."}
                # Older target objects use the current matching check receipt.
                check_id = displayed_target.get("check_id", check["last_success_id"])
                if not check_id or check_id != check["last_success_id"] or check["apply_check_consumed"]:
                    return {"ok": False, "stale": True,
                            "error": "The update check is no longer valid for installation. Check again before installing."}
                if channel == "nightly":
                    revision = candidate
            if expected_channel and (
                    channel != expected_channel
                    or not self.store.settings.get("auto_update", False)
                    or not self.store.settings.get("update_check", True)
                    or self.store.settings.get("_latest_version") != expected_release):
                return {"ok": False,
                        "error": "update channel, release or scheduled update preference "
                                 "changed after the check; update not launched"}
            try:
                stall = int(self.store.settings.get(
                    "stalled_timeout_minutes") or 0)
            except (TypeError, ValueError):
                stall = 0
            if selfupdate.queue_busy(self.queue, stall_minutes=stall):
                retry = ("the next daily check can try again"
                         if expected_channel else "try again when downloads and imports finish")
                return {"ok": False, "deferred": True,
                        "error": f"Downloads or imports are in flight. No update started; {retry}."}
            if channel in ("alpha", "beta", "rc") and (
                    self.store.settings.get("_update_checked_channel") != channel
                    or self.store.settings.get("_update_state") != "available"):
                return {"ok": False, "error": "Check the selected preview channel before applying it"}
            latest = (expected_release if expected_channel else
                      str(self.store.settings.get("_latest_version") or ""))
            if channel == "nightly":
                latest = latest or VERSION
            target, why = selfupdate.resolve_target(env, channel, latest)
            if not target:
                return {"ok": False, "error": why}
            # The same lock protects HTTP settings writes. The target remains
            # pinned to the checked release, never re-read as origin/main.
            # Persist consumption before launch so recovery on the same build
            # cannot make that browser receipt usable again.
            if check_id is not None:
                settings = self.store.settings
                previous = settings.get("_update_consumed_check_id")
                settings["_update_consumed_check_id"] = check_id
                try:
                    self.store.save(raise_on_error=True)
                except OSError:
                    if previous is None:
                        settings.pop("_update_consumed_check_id", None)
                    else:
                        settings["_update_consumed_check_id"] = previous
                    log.warning("Could not save the update receipt. No update was started.")
                    return {"ok": False, "error": "Could not save the update receipt. No update was started."}
            result = (selfupdate.launch(env, target, expected_revision=revision)
                      if revision else selfupdate.launch(env, target))
            if check_id is not None and not result.get("ok"):
                result["check_required"] = True
        if result.get("ok"):
            self.store.record(Event(kind="update", game="", platform="",
                                    release=VERSION,
                                    detail=f"self-update to {target} started "
                                           f"from {env.commit}"))
            self.store.save()
        return result

    @staticmethod
    def _preview_build_identity(build: dict) -> dict:
        """Identify the exact installed pull request build."""
        return {key: build.get(key) for key in (
            "type", "source_repository", "source_ref", "source_revision")}

    def record_preview_check(self, build: dict, result: dict, *, started_ns: int) -> dict:
        """Persist the newest preview request even when requests finish out of order."""
        key = "_preview_check"
        with self._lock:
            check = {**result, "checked_at": datetime.now(timezone.utc).isoformat()}
            settings = self.store.settings
            previous = settings.get(key)
            identity = self._preview_build_identity(build)
            if started_ns < self._last_preview_check_started_ns:
                if isinstance(previous, dict) and previous.get("build") == identity:
                    return previous["result"]
                return check
            if (check["state"] == "unavailable" and isinstance(previous, dict)
                    and previous.get("build") == identity):
                old_result = previous.get("result")
                if isinstance(old_result, dict) and old_result.get("installed_at"):
                    check["installed_at"] = old_result["installed_at"]
            settings[key] = {"build": identity, "result": check}
            try:
                self.store.save(raise_on_error=True)
            except OSError:
                if previous is None:
                    settings.pop(key, None)
                else:
                    settings[key] = previous
                raise
            self._last_preview_check_started_ns = started_ns
        return check

    def update_status(self) -> dict:
        """Expose the current verdict separately from cached release and errors."""
        from . import lxc_update, selfupdate, update_safety

        env = selfupdate.detect()
        lxc_switch = self.auth.enabled and lxc_update.supported(self.store.path)
        worker_available = env.can_apply and update_safety.worker_tools_available()
        check = self._update_check_view()
        configured = bool(self.store.settings.get("auto_update", False))
        scheduled = bool(self.store.settings.get("update_check", True))
        build = get_build_info(VERSION)
        development = build.get("type") == "development"
        effective = (configured and scheduled and worker_available
                     and check["channel"] == "stable"
                     and _comparable_version(VERSION) and not development)
        if not configured:
            capability_reason = "disabled"
        elif not scheduled:
            capability_reason = "update_check_disabled"
        elif not worker_available:
            capability_reason = "install_cannot_self_update"
        elif check["channel"] in ("alpha", "beta", "rc"):
            capability_reason = "preview_channel_manual_apply"
        elif check["channel"] != "stable":
            capability_reason = "nightly_revision_check_not_supported"
        elif not _comparable_version(VERSION):
            capability_reason = "running_version_unknown"
        elif development:
            capability_reason = "development_build"
        else:
            capability_reason = "enabled"
        worker_reserved = lxc_update.reserved() if lxc_switch else selfupdate.worker_reserved(env)
        with self._lock:
            if worker_reserved is None and not self._update_worker_status_unverified:
                log.warning("Could not verify %s updater status", "LXC" if lxc_switch else "Git")
            self._update_worker_status_unverified = worker_reserved is None
            preview_pending = self._preview_request_lock.locked()
            last_preview_request_id = self._last_preview_request_id
            preview_request_guard = self._preview_request_guard
            receipt = self.store.settings.get("_preview_check")
            preview_check = (receipt.get("result") if isinstance(receipt, dict)
                             and receipt.get("build") == self._preview_build_identity(build) else None)
        lxc_result, lxc_attempt = lxc_update.last_result() if lxc_switch else ("", "")
        plugin_update_pending, plugin_receipts, plugins, catalogue_check_available = hub.plugin_update_status()
        return {
            "running_version": VERSION,
            "preview": release_controls.active_preview(env),
            "preview_request_pending": preview_pending,
            "last_preview_request_id": last_preview_request_id,
            "preview_request_guard": preview_request_guard,
            "worker_reserved": worker_reserved,
            "lxc_channel_switch": lxc_switch,
            "lxc_update_result": lxc_result,
            "lxc_update_attempt": lxc_attempt,
            "channels": list(release_controls.CHANNELS),
            "build": build,
            "preview_check": preview_check,
            "latest_version": check["latest_version"],
            "update_available": check["update_available"],
            "check_status": {key: value for key, value in check.items()
                             if key not in ("latest_version", "update_available")},
            "install": {"kind": env.kind, "detail": env.detail,
                        "branch": env.branch, "commit": env.commit,
                        "repo": env.repo, "can_apply": env.can_apply,
                        "windows_version": selfupdate.windows_version_label(),
                        "android_version": selfupdate.android_version_label(),
                        "worker_tools_available": worker_available},
            "settings": {
                "update_check": scheduled,
                "auto_update": configured,
                "auto_update_effective": effective,
                "auto_update_reason": capability_reason,
                "update_channel": check["channel"],
                "update_channel_managed": check["channel_managed"],
                "auto_update_plugins": bool(
                    self.store.settings.get("auto_update_plugins", False)),
            },
            "plugin_update_supported": hub.plugin_update_supported(),
            "plugin_catalogue_check_available": catalogue_check_available,
            "plugin_update_pending": plugin_update_pending,
            "plugin_update_result": plugin_receipts[next(reversed(plugin_receipts))] if plugin_receipts else None,
            "plugin_update_receipts": plugin_receipts,
            "plugins": plugins,
            "docker_guidance": (selfupdate.docker_guidance()["guidance"]
                                if env.kind == "docker" else []),
            "update_log": selfupdate.read_log(env),
        }

    def fetch_asset(self, url: str) -> tuple[int, str, bytes]:
        """One library image, fetched server-side for the browser.

        Exists for the mixed-content case: a library on http:// behind an
        https proxy cannot hand its covers to a secure page directly, so
        ROMarr — which talks to the library over the internal network anyway
        — relays the bytes. The response is same-origin with the UI, which
        is a scheme the browser already trusts.

        NOT an open proxy. The URL's origin must equal a configured
        library's origin, and nothing else is ever fetched: without that
        rule this endpoint would turn every session holder into a scanner
        of ROMarr's own network. Returns (status, content-type, body).
        """
        import requests as _requests
        from urllib.parse import urlsplit

        wanted = str(url or "").strip()
        parts = urlsplit(wanted)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return 400, "application/json", b'{"error":"http(s) URL required"}'
        origin = f"{parts.scheme}://{parts.netloc}"
        allowed = set()
        for cfg, backend in self.game_libraries:
            base = str(cfg.get("url") or "") or str(
                getattr(getattr(backend, "_config", None), "base_url", "") or "")
            b = urlsplit(base)
            if b.scheme and b.netloc:
                allowed.add(f"{b.scheme}://{b.netloc}")
        if origin not in allowed:
            return 403, "application/json", \
                b'{"error":"not a configured library origin"}'
        session = getattr(self, "_asset_session", None)
        if session is None:
            session = _requests.Session()
            adapter = _requests.adapters.HTTPAdapter(
                pool_connections=64,
                pool_maxsize=64,
                max_retries=3,
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._asset_session = session
        try:
            response = session.get(wanted, timeout=20, stream=True)
        except _requests.RequestException as err:
            log.warning("asset proxy fetch failed for %s: %s", origin, err)
            return 502, "application/json", b'{"error":"library unreachable"}'
        with response:
            if response.status_code != 200:
                return response.status_code, "application/json", \
                    b'{"error":"library did not serve the asset"}'
            # Covers are small; screenshots are not tiny. 10 MB bounds a
            # mistake (an HTML error page, a video) without bounding art.
            body = response.content[:10 * 1024 * 1024]
            ctype = response.headers.get("Content-Type") or "image/png"
            return 200, ctype.split(";")[0].strip(), body


    def _portal_targets(self) -> dict[str, dict]:
        """Allowed library and request-frontend origins mapped to stored credentials."""
        from urllib.parse import urlsplit

        targets: dict[str, dict] = {}
        env_user = str(self._env.get("LIBRARY_USERNAME") or self._env.get("ROMM_USERNAME") or "")
        env_pass = str(self._env.get("LIBRARY_PASSWORD") or self._env.get("ROMM_PASSWORD") or "")
        env_key = str(self._env.get("LIBRARY_API_KEY") or self._env.get("ROMM_API_TOKEN") or "")

        def register(raw_url: str, cfg: dict | None = None) -> None:
            b = urlsplit(str(raw_url or "").strip())
            if b.scheme not in ("http", "https") or not b.netloc:
                return
            origin = f"{b.scheme}://{b.netloc}"
            c = cfg or {}
            existing = targets.get(origin) or {}
            username = str(c.get("username") or existing.get("username") or env_user)
            password = str(c.get("password") or existing.get("password") or env_pass)
            api_key = str(c.get("api_key") or existing.get("api_key") or env_key)
            if username == "********":
                username = existing.get("username") or env_user
            if password == "********":
                password = existing.get("password") or env_pass
            if api_key == "********":
                api_key = existing.get("api_key") or env_key
            targets[origin] = {
                "origin": origin,
                "username": username,
                "password": password,
                "api_key": api_key,
            }

        for cfg in self.store.list_items("libraries"):
            register(str(cfg.get("url") or ""), cfg)
        for cfg, backend in self.game_libraries:
            base = str(cfg.get("url") or "") or str(
                getattr(getattr(backend, "_config", None), "base_url", "") or "")
            register(base, cfg)
        for extra in (
            getattr(self, "ggrequestz_url", ""),
            self.store.settings.get("_romm_url", ""),
            self._env.get("ROMM_URL", ""),
            self._env.get("ROMM_PUBLIC_URL", ""),
            self._env.get("GGREQUESTZ_URL", ""),
        ):
            if extra:
                register(str(extra))
        def on_moveweight(url: str) -> bool:
            host = (urlsplit(url).hostname or "") if "://" in url else ""
            return host == "moveweight.com" or host.endswith(".moveweight.com")

        if on_moveweight(str(self._env.get("GGREQUESTZ_URL", ""))) or on_moveweight(str(self._env.get("ROMM_URL", ""))):
            register("https://romm.moveweight.com")
        return targets

    #: RomM's own save, state and device-sync API. Argosy keeps its saves
    #: there, so these calls always go to RomM when one is set up.
    ROMM_SAVE_PATHS = ("/api/saves", "/api/states", "/api/sync", "/api/devices",
                       "/api/play_sessions")

    def _romm_origin_for(self, sub_path: str, targets: dict) -> str:
        """The RomM origin a save or device-sync call must go to, or "".

        The portal shell follows whichever library was opened last, so with
        RomM and Gaseous (or Retrom) both set up, Argosy's save uploads could
        otherwise land on a server that has no save API, and fail.
        """
        from urllib.parse import urlsplit
        if not str(sub_path or "").startswith(self.ROMM_SAVE_PATHS):
            return ""
        romm = self._save_sync_romm()
        base = urlsplit(str(getattr(getattr(romm, "_config", None), "base_url", "") or ""))
        origin = f"{base.scheme}://{base.netloc}" if base.scheme and base.netloc else ""
        return origin if origin in targets else ""

    def active_portal_url(self) -> str:
        """The currently active portal origin, or the first configured library origin."""
        active = str(getattr(self, "_active_portal_url", "") or "").strip()
        targets = self._portal_targets()
        if active and active in targets:
            return active
        if targets:
            first = next(iter(targets))
            self._active_portal_url = first
            return first
        return ""

    @staticmethod
    def _inject_portal_shim(html_bytes: bytes, origin: str, initial_path: str = "/") -> bytes:
        """Inject a same-origin history + fetch/XHR rewrite shim into proxied HTML."""
        try:
            text = html_bytes.decode("utf-8", errors="replace")
        except Exception:
            return html_bytes
        import re
        text = re.sub(r'\s+crossorigin(?:="[^"]*")?', '', text)
        safe_origin = json.dumps(origin).replace("<", "\\u003c")
        safe_path = json.dumps(initial_path if initial_path.startswith("/") else "/" + initial_path).replace("<", "\\u003c")
        socket_paths = json.dumps(sorted(portal_socket.SOCKET_PATHS))
        shim = (
            "<script>(function(){"
            f"var TARGET={safe_origin};"
            f"var INIT_PATH={safe_path};"
            "var PROXY='/api/v1/portal/proxy?url='+encodeURIComponent(TARGET)+'&path=';"
            "try{if(location.pathname.indexOf('/api/v1/portal/proxy')===0){"
            "history.replaceState(null,'',INIT_PATH);}}catch(e){}"
            "function rw(u){"
            "if(typeof u!=='string'||!u)return u;"
            "if(u.indexOf('/api/v1/portal/proxy')===0)return u;"
            "if(u.indexOf(location.origin+'/')===0)u=u.slice(location.origin.length);"
            "if(u.indexOf('api/')===0)u='/'+u;"
            "if(u.charAt(0)==='/'&&u.charAt(1)!=='/')return PROXY+encodeURIComponent(u);"
            "if(u.indexOf(TARGET)===0)return PROXY+encodeURIComponent(u.slice(TARGET.length)||'/');"
            "return u;}"
            "var _f=window.fetch;"
            "if(_f){window.fetch=function(i,init){"
            "if(typeof i==='string')i=rw(i);"
            "else if(i&&typeof i.url==='string'){try{i=new Request(rw(i.url),i);}catch(e){}}"
            "return _f.call(this,i,init);};}"
            "var _o=XMLHttpRequest.prototype.open;"
            "XMLHttpRequest.prototype.open=function(m,u){"
            "var a=Array.prototype.slice.call(arguments);a[1]=rw(u);"
            "return _o.apply(this,a);};"
            "var WS=window.WebSocket;"
            f"var SOCKETS={socket_paths};"
            "if(WS){window.WebSocket=new Proxy(WS,{construct:function(c,a,n){"
            "try{var u=new URL(a[0],location.href);"
            "if(/^(https?|wss?):$/.test(u.protocol)&&SOCKETS.indexOf(u.pathname)!==-1&&"
            "(u.host===location.host||u.host===new URL(TARGET).host)){"
            "var relay=new URL(PROXY+encodeURIComponent(u.pathname+u.search),location.origin);"
            "relay.protocol=location.protocol==='https:'?'wss:':'ws:';a[0]=relay.href;}"
            "}catch(e){}return Reflect.construct(c,a,n);}});}"
            + portal_player.PLAYER_SHIM
            + "})();</script>"
        )
        lower = text.lower()
        idx = lower.find("<head>")
        if idx != -1:
            pos = idx + len("<head>")
            text = text[:pos] + shim + text[pos:]
        elif "<html" in lower:
            text = shim + text
        else:
            text = shim + text
        return text.encode("utf-8")

    def proxy_portal(self, url: str = "", path: str = "", *,
                     with_credentials: bool = True,
                     method: str = "GET", body: bytes | None = None,
                     content_type: str = "", accept: str = "",
                     range_header: str = "") -> tuple[int, str, bytes]:
        """Same-origin authenticated reverse proxy for the Supportive Library Shell.

        Relays HTML, API calls, and assets to a configured library server
        (RomM, Retrom, Gaseous, Gameyfin, or GG Requestz), injecting stored
        library credentials server-side so cross-origin cookies, OIDC
        X-Frame-Options blocks, and HTTPS->HTTP mixed-content blocks never
        break the embedded shell. Restricted strictly to configured origins.
        """
        import requests as _requests
        from urllib.parse import urlsplit

        targets = self._portal_targets()
        explicit_url = str(url or "").strip()
        wanted = explicit_url or self.active_portal_url()
        sub_path = str(path or "").strip()
        if not sub_path and wanted:
            parts = urlsplit(wanted)
            sub_path = parts.path or "/"
            if parts.query:
                sub_path = f"{sub_path}?{parts.query}"
        if not sub_path.startswith("/"):
            sub_path = "/" + sub_path
        # Disambiguate subpath requests when both RomM (/assets/...) and
        # Jellyfin/JellyEmu (/web/..., /System/..., etc.) are configured.
        if not explicit_url and targets:
            _jf_prefixes = (
                "/web/", "/web", "/System/", "/Users/", "/Branding/",
                "/Items/", "/Library/", "/DisplayPreferences/", "/Sessions/",
                "/Devices/", "/Plugins/", "/Playback/", "/Videos/",
                "/Audio/", "/Images/", "/jellyemu/",
            )
            if sub_path.startswith(_jf_prefixes):
                for _orig, _meta in targets.items():
                    if str(_meta.get("type") or "").lower() == "jellyemu":
                        wanted = _orig
                        break
            elif sub_path.startswith(("/_app/", "/GGR_Logo")):
                for _orig, _meta in targets.items():
                    if str(_meta.get("type") or "").lower() == "ggrequestz":
                        wanted = _orig
                        break
            elif sub_path.startswith("/assets/"):
                _cur_meta = targets.get(wanted.rstrip("/"), {})
                if str(_cur_meta.get("type") or "").lower() == "jellyemu":
                    for _orig, _meta in targets.items():
                        if str(_meta.get("type") or "").lower() != "jellyemu":
                            wanted = _orig
                            break

        if not explicit_url:
            wanted = self._romm_origin_for(sub_path, targets) or wanted

        # Standalone ROMarr local emulation & Argosy fallback response when no external library is configured
        if not wanted or not targets:
            if sub_path.startswith("/api/heartbeat"):
                payload = {
                    "SYSTEM": {
                        "version": VERSION,
                        "romm_version": "5.1.0-romarr",
                        "arch": "x86_64",
                        "os": "Linux"
                    },
                    "METADATA_SOURCES": {
                        "libretro_api_enabled": True,
                        "steam_grid_db_enabled": True
                    },
                    # No RomM behind this ROMarr, so there is nowhere for
                    # Argosy to keep saves: say so rather than let uploads fail.
                    "SAVE_SYNC": {
                        "enabled": False,
                        "snapshots_enabled": False
                    }
                }
                return 200, "application/json", json.dumps(payload).encode("utf-8")
            if sub_path.startswith("/api/users/me"):
                payload = {
                    "id": 1,
                    "username": "romarr",
                    "enabled": True,
                    "role": "admin",
                    "avatar_path": None,
                    "updated_at": None,
                    "ra_username": None
                }
                return 200, "application/json", json.dumps(payload).encode("utf-8")
            if sub_path.startswith("/api/permissions/me"):
                payload = {
                    "is_admin": True,
                    "hidden": {"platforms": [], "roms": []}
                }
                return 200, "application/json", json.dumps(payload).encode("utf-8")
            if sub_path.startswith("/api/platforms"):
                plats = []
                for idx, p in enumerate(PLATFORMS, 1):
                    plats.append({
                        "id": idx,
                        "slug": p.slug,
                        "name": p.name,
                        "fs_slug": p.slug,
                        "rom_count": 0,
                        "display_name": p.name,
                        "url_logo": None,
                        "firmware": []
                    })
                return 200, "application/json", json.dumps(plats).encode("utf-8")
            if sub_path.startswith("/api/roms"):
                return 200, "application/json", b'{"items":[],"total":0,"page":1,"size":50,"pages":0}'
            return 400, "application/json", b'{"error":"http(s) URL required"}'

        parts = urlsplit(wanted)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return 400, "application/json", b'{"error":"http(s) URL required"}'
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in targets:
            return 403, "application/json", b'{"error":"not a configured library origin"}'

        if explicit_url:
            self._active_portal_url = origin
        creds = targets[origin]
        sub_path = str(path or "").strip()
        if not sub_path:
            sub_path = parts.path or "/"
            if parts.query:
                sub_path = f"{sub_path}?{parts.query}"
        if not sub_path.startswith("/"):
            sub_path = "/" + sub_path
        if has_unsafe_path_segments(sub_path):
            return 400, "application/json", b'{"error":"invalid path"}'

        sessions = getattr(self, "_portal_sessions", None)
        if sessions is None:
            sessions = {}
            self._portal_sessions = sessions
        session = sessions.get(origin)
        if session is None:
            session = _requests.Session()
            adapter = _requests.adapters.HTTPAdapter(
                pool_connections=64,
                pool_maxsize=64,
                max_retries=3,
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            sessions[origin] = session

        auth = None
        if with_credentials:
            if creds.get("username") and creds.get("password"):
                auth = (creds["username"], creds["password"])
            session.auth = auth
        else:
            # A fresh session: no stored credential and none of the signed-in
            # library session's cookies. trust_env=False also stops requests
            # from reading ~/.netrc, which would otherwise attach Basic auth
            # for the library host; proxies and the CA bundle the environment
            # configures are carried over explicitly.
            session = _requests.Session()
            session.trust_env = False
            # get_environ_proxies applies NO_PROXY for this exact URL, as the
            # environment-trusting session would have.
            session.proxies.update(
                _requests.utils.get_environ_proxies(origin + sub_path))
            bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
            if bundle:
                session.verify = bundle

        headers: dict[str, str] = {}
        if content_type:
            headers["Content-Type"] = content_type
        if accept:
            headers["Accept"] = accept
        if range_header:
            headers["Range"] = range_header
        if with_credentials and creds.get("api_key") and not auth:
            headers["X-Api-Key"] = creds["api_key"]
            headers["X-Emby-Token"] = creds["api_key"]
            headers["Authorization"] = f"Bearer {creds['api_key']}"
        csrf = session.cookies.get("romm_csrftoken") if with_credentials else None
        if csrf:
            headers["X-CSRFToken"] = csrf

        upstream_url = origin + sub_path
        try:
            response = session.request(
                method.upper(),
                upstream_url,
                data=body if method.upper() in ("POST", "PUT", "PATCH", "DELETE") else None,
                headers=headers,
                auth=auth,
                timeout=30,
                allow_redirects=True,
                stream=True,
            )
        except _requests.RequestException as err:
            log.warning("portal proxy fetch failed for %s: %s", upstream_url, err)
            return 502, "application/json", b'{"error":"library unreachable"}'
        with response:
            ctype = response.headers.get("Content-Type") or "application/octet-stream"
            if "text/html" in ctype.lower() and method.upper() == "GET":
                raw = response.content[:10 * 1024 * 1024]
                final_path = urlsplit(str(getattr(response, "url", "") or "")).path
                is_jf_web = final_path.startswith("/web/") or final_path == "/web"
                effective_path = final_path if is_jf_web else sub_path
                raw = self._inject_portal_shim(raw, origin, effective_path)
                ctype = "text/html; charset=utf-8"
                if response.status_code == 200 and is_jf_web:
                    import re as _re
                    html_text = raw.decode("utf-8", errors="replace")
                    # Strip no-referrer and embedded manifest.json so assets keep
                    # same-origin routing and forward-auth proxies don't CORS-block.
                    html_text = _re.sub(
                        r'<meta\s+name=["\']referrer["\'][^>]*>',
                        "",
                        html_text,
                        flags=_re.IGNORECASE,
                    )
                    html_text = _re.sub(
                        r'<link\s+rel=["\']manifest["\'][^>]*>',
                        "",
                        html_text,
                        flags=_re.IGNORECASE,
                    )
                    html_text = _re.sub(
                        r'<script\b[^>]*serviceworker\.js[^>]*>\s*</script>',
                        "",
                        html_text,
                        flags=_re.IGNORECASE,
                    )
                    if "<base " not in html_text.lower():
                        html_text = _re.sub(
                            r"(<head\b[^>]*>)",
                            r'\1<base href="/web/">',
                            html_text,
                            count=1,
                            flags=_re.IGNORECASE,
                        )
                    # Rewrite relative Jellyfin script/stylesheet paths to explicit
                    # root-relative /web/... paths so preload scanners and proxies
                    # never resolve them against /api/v1/portal/.
                    html_text = _re.sub(
                        r'(<(?:script|link)\b[^>]*?\s(?:src|href)=["\'])(?!(?:https?:|//|/|data:))([^"\']+["\'])',
                        r'\1/web/\2',
                        html_text,
                        flags=_re.IGNORECASE,
                    )
                    raw = html_text.encode("utf-8")
                elif response.status_code == 200 and "/_app/" in raw.decode("utf-8", errors="replace"):
                    import re as _re
                    html_text = raw.decode("utf-8", errors="replace")
                    if "<base " not in html_text.lower():
                        html_text = _re.sub(
                            r"(<head\b[^>]*>)",
                            r'\1<base href="/">',
                            html_text,
                            count=1,
                            flags=_re.IGNORECASE,
                        )
                    html_text = html_text.replace('"./_app/', '"/_app/').replace("'./_app/", "'/_app/")
                    raw = html_text.encode("utf-8")
            else:
                raw = response.content[:500 * 1024 * 1024]
            return ProxyResponse(response.status_code, ctype, raw, dict(response.headers))

    def _auto_import_summary(self) -> str:
        done = self.import_finished(retry_failed=False)
        if not done:
            return "nothing finished"
        ok = sum(1 for d in done if d.get("ok"))
        return f"imported {ok} of {len(done)} finished download(s)"

    def connect_steam(self, steam_id: str) -> dict:
        """Save a verified SteamID64 as a list, and sync it immediately.

        Called only after `connect.steam_verify` has checked the assertion
        with Steam, so the id here is one Steam vouched for rather than one
        a caller supplied.
        """
        existing = next((cfg for cfg in self.store.list_items("import_lists")
                         if cfg.get("type") == "steam"
                         and str(cfg.get("steam_id")) == str(steam_id)), None)
        cfg = existing or {"name": "Steam library", "type": "steam",
                           "platform": "", "enable": True}
        cfg["steam_id"] = str(steam_id)
        cfg["profile"] = str(steam_id)      # the keyless public-profile path
        cfg["source"] = "owned"
        saved = self.store.put_item("import_lists", cfg)
        result = self.list_sync()
        return {"ok": True, "id": saved.get("id"), "steam_id": steam_id,
                "message": f"Steam connected. {result.get('message', '')}".strip()}

    def scan_launchers(self) -> dict:
        """Every game the launchers on THIS machine have installed.

        Useful directly when ROMarr runs on the gaming PC, which is a common
        Windows install; when it runs on a server,
        `scripts/connect_launchers.py` performs the same scan on the PC and
        pushes the result here. Either way no store credential is involved:
        the launchers already wrote their libraries to disk.
        """
        from .launchers import scan_all

        try:
            games = scan_all()
        except Exception as exc:            # noqa: BLE001 - best effort
            log.warning("launcher scan failed: %s", exc)
            return {"items": [], "error": f"scan failed: {exc.__class__.__name__}"}
        counts: dict[str, int] = {}
        for game in games:
            counts[game.launcher] = counts.get(game.launcher, 0) + 1
        return {
            "items": [{"name": g.name, "launcher": g.launcher, "path": g.path,
                       "store_id": g.store_id, "installed": g.installed}
                      for g in games],
            "counts": counts,
            "total": len(games),
        }

    def save_device_library(self, body: dict) -> dict:
        """Replace one device's catalogue with its most recent report."""
        report = device_report(body, now_iso())
        with self._lock:
            stored = self.store.list_items("owned_devices")
            if len(stored) >= 24 and not any(row["id"] == report["id"] for row in stored):
                raise OverflowError("This server already has 24 device reports")
            self.store.put_item("owned_devices", report, require_persist=True)
        return {"ok": True, "count": len(report["games"])}

    def connect_launchers(self, name: str = "Local launchers",
                          platform: str = "", *, report: bool = False) -> dict:
        """Scan this machine and report it or save an acquisition list."""
        found = self.scan_launchers()
        if found.get("error"):
            return found
        if not found["items"] and not report:
            return {"ok": False, "added": 0,
                    "message": "no launcher libraries found on this machine"}
        if report:
            host = socket.gethostname()
            slug = re.sub(r"[^a-z0-9_.-]", "-", host.lower()).lstrip("._-")[:73]
            os_name = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}.get(
                host_platform.system(), "other")
            saved = self.save_device_library({
                "device_id": slug or "local-romarr", "name": host[:100], "os": os_name,
                "games": [{**game, "provider": game["launcher"]} for game in found["items"]],
            })
            return {**saved, "message": f"Reported {saved['count']} game(s) from {host}"}
        content = "\n".join(g["name"] for g in found["items"])
        saved = self.store.put_item("import_lists", {
            "name": name, "type": "paste", "platform": platform,
            "content": content, "enable": True,
        })
        return {"ok": True, "id": saved.get("id"), "total": found["total"],
                "counts": found["counts"],
                "message": f"connected {found['total']} game(s) from "
                           f"{len(found['counts'])} launcher(s)"}

    def list_sync(self) -> dict:
        """Sync every enabled import list into Wanted.

        Each list carries a ledger of what it already added. A title is added
        once, ever: a list is an instruction to acquire, not a state to
        enforce, and without the ledger every re-sync would resurrect titles
        that were acquired, imported and fulfilled -- a slow loop
        re-downloading its own history.
        """
        if not self._list_sync_lock.acquire(blocking=False):
            return {"added": 0, "busy": True, "message": "List sync is already running"}
        try:
            return self._sync_import_lists()
        finally:
            self._list_sync_lock.release()

    def reconnect_import_list(self, item_id: str, pasted: str) -> dict:
        """Test a replacement credential before updating one account snapshot."""
        from .connect import RECONNECT_FIELDS, extract_value
        from .lists import fetch_entries

        original = self.store.get_item("import_lists", item_id)
        if original is None:
            return {"error": "This import list no longer exists"}
        field = RECONNECT_FIELDS.get(original.get("type"))
        if not field:
            return {"error": "This source cannot be reconnected here"}
        if original["type"] == "steam" and not original.get("steam_id"):
            return {"error": "Link your Steam account before adding its Web API key"}
        if not isinstance(pasted, str) or not 0 < len(pasted) <= 8192:
            return {"error": "Paste a credential from the provider page"}
        try:
            value = extract_value(field, pasted)
        except ValueError:
            return {"error": "Paste the credential from the provider page"}
        if not value or any(char.isspace() for char in value):
            return {"error": "Paste the credential from the provider page"}
        candidate = {**original, field: value}
        try:
            entries = fetch_entries(candidate)
        except requests.RequestException:
            return {"error": "The provider could not read this library. Check its connection and try again."}
        except ValueError as err:
            return {"error": str(err)}
        at = now_iso()
        candidate["last_sync"] = {"at": at, "fetched": len(entries)}
        if owned_provider(candidate):
            candidate["owned_snapshot"] = {"at": at, "games": [
                {"name": entry.game, "store_id": entry.store_id} for entry in entries
            ]}
        candidate["unmatched"] = list(dict.fromkeys(
            entry.game for entry in entries
            if resolve(entry.platform or candidate.get("platform") or "") is None))[:500]
        if not self.store.replace_list_sync(original, candidate):
            return {"error": "The list changed during the check. Reopen it and try again."}
        return {"ok": True, "fetched": len(entries)}

    def _sync_import_lists(self) -> dict:
        """Read each list once and retain storefront entries beside its ledger."""
        from .lists import fetch_entries
        lists = self.store.list_items("import_lists")
        if not lists:
            return {"added": 0, "message": "no lists configured"}
        added = known = unknown = failed_lists = 0
        failures: list[dict] = []
        for cfg in lists:
            if not cfg.get("enable", True):
                continue
            original = dict(cfg)
            try:
                entries = fetch_entries(cfg)
                synced_at = now_iso()
                cfg["last_sync"] = {"at": synced_at, "fetched": len(entries)}
            except Exception as err:
                # Which list failed matters, and so does WHY: "2 list(s)
                # unreadable" sends somebody hunting through logs for a
                # sentence the connector already wrote. A ValueError here
                # is a message written for the operator; anything else is
                # named by type.
                reason = (str(err) if isinstance(err, ValueError)
                          else f"{err.__class__.__name__} talking to the store")
                log.warning("import list %r failed: %s", cfg.get("name"), reason)
                failures.append({"id": cfg.get("id"),
                                 "name": cfg.get("name"), "reason": reason})
                cfg["last_sync"] = {"at": now_iso(), "error": reason}
                self.store.replace_list_sync(original, cfg)
                failed_lists += 1
                continue
            if owned_provider(cfg):
                cfg["owned_snapshot"] = {"at": synced_at, "games": [
                    {"name": entry.game, "store_id": entry.store_id} for entry in entries
                ]}
            # Epic swaps its single-use code for a refresh token during the
            # fetch; persisting that is what makes the next sync silent.
            if cfg.get("epic_refresh") and not cfg.get("_epic_saved"):
                cfg["epic_code"] = ""
                cfg["_epic_saved"] = True
            ledger = set(cfg.get("added") or [])
            pending = []
            seen_unmatched = set()
            # Titles with no ROM platform -- a Battle.net or PSN library is
            # mostly modern games -- are kept on the list, visibly, rather
            # than discarded. "133 skipped" with no way to see which 133 is
            # how somebody concludes the connector is broken.
            unmatched: list[str] = []
            for entry in entries:
                platform = resolve(entry.platform or cfg.get("platform") or "")
                if platform is None:
                    unknown += 1
                    if entry.game not in seen_unmatched:
                        seen_unmatched.add(entry.game)
                        unmatched.append(entry.game)
                    continue
                key = f"{platform.slug}/{entry.game.strip().lower()}"
                if key in ledger:
                    known += 1
                    continue
                ledger.add(key)
                pending.append((entry.game, platform.slug))
            cfg["added"] = sorted(ledger)
            cfg["unmatched"] = unmatched[:500]
            if self.store.replace_list_sync(original, cfg, pending):
                added += len(pending)
        message = f"added {added} to Wanted"
        if known:
            message += f", {known} already added before"
        if unknown:
            message += (f", {unknown} kept aside with no ROM platform "
                        "(normal for modern store titles -- see each "
                        "list's Edit view)")
        if failed_lists:
            # Name them, with the reason. The count alone is the least
            # useful half of what is known here.
            message += "; " + "; ".join(
                f"{f['name']}: {f['reason']}" for f in failures)
        return {"added": added, "known": known, "unknown": unknown,
                "failed_lists": failed_lists, "failures": failures,
                "message": message}

    def run_command(self, name: str) -> dict:
        """The Tasks page. Names match how *arr labels its commands."""
        if name == "MissingGameSearch":
            return self.search_missing()
        if name == "ImportCompleted":
            done = self.import_finished()
            waiting = [r for r in done if r.get("waiting")]
            message = f"Imported {len(done) - len(waiting)}"
            if waiting:
                # A repack still unpacking or waiting for its scan has not
                # imported. With automatic import off, nothing else will.
                message += (f"; {len(waiting)} still unpacking or waiting for a malware "
                            "scan, run Import completed again later")
            return {"imported": done, "message": message}
        if name == "RssSync":
            return {"message": self.rss_sync()}
        if name == "FailedDownloads":
            return self.retire_dead_downloads()
        if name == "ListSync":
            return self.list_sync()
        if name == "FreeGameCollector":
            return {"message": self._collect_free_games()}
        if name == "UpdateCheck":
            return self.check_update(manual=True)
        if name == "ApplyUpdate":
            return self.apply_update()
        if name == "PluginUpdateCheck":
            return hub.check_plugin_updates()
        if name == "PluginUpdate":
            return self.update_plugins()
        if name == "RefreshLibrary":
            self.request_library_refresh()
            counted, failed = 0, []
            for cfg, backend in self.game_libraries:
                label = cfg.get("name") or getattr(backend, "name", "library")
                try:
                    counted += backend.count()
                except Exception as err:
                    # Named, because "unreachable" without saying which server
                    # is useless once there is more than one.
                    failed.append(f"{label} unreachable ({err.__class__.__name__})")
            if not self.game_libraries:
                return {"message": "no library configured"}
            where = f"{len(self.game_libraries)} librar" + \
                    ("y" if len(self.game_libraries) == 1 else "ies")
            msg = f"Re-reading {where} in the background; {counted} games counted"
            return {"message": msg + ("; " + ", ".join(failed) if failed else "")}
        if name == "Decompress":
            return self.decompress_batch()
        if name == "SaveSync":
            started = self.save_sync_start()
            if not started.get("ok"):
                return {"error": started.get("error") or "Save sync did not start."}
            return {"message": started.get("message") or "Syncing game saves.",
                    "running": True}
        return {"error": f"unknown command: {name}"}

    def decompress_batch(self, directory: str = "", *,
                         delete_originals: bool = False,
                         dry_run: bool = False) -> dict:
        """Batch decompression: extract, validate against DATs, then delete.

        The workflow issue #22 asked for. Compressatorium does the extraction
        it has a tool for (CHD, RVZ, Z3DS, NSZ, CSO, single-cartridge 7z/zip);
        ROMarr extracts RAR sets and multi-file archives itself (#224), and
        does the verification, because ROMarr holds the DAT index and the
        question "is this the published dump" is answered here, not by the
        extractor. The service is found through COMPRESSATORIUM_URL or the
        preinstalled Compressatorium plugin's `url`; without either, the local
        work still runs and the report says which files were skipped.

        Deletion is off by default and gated on verification: a file is
        deleted only when every output it produced matched a DAT entry.
        An "unknown" output is kept -- no DAT does not mean bad file, and
        deleting on unknown would destroy homebrew and translations.
        """
        root = directory or str(self.store.settings.get("decompress_path") or "")
        if not root:
            return {"error": "no directory given -- pass 'directory' in the "
                             "request body or set decompress_path in settings"}
        from . import compressatorium_plugin
        url, api_key, _source = compressatorium_plugin.connection(self._env)
        report = run_decompress_batch(
            root,
            compressatorium_url=url,
            compressatorium_api_key=api_key,
            dats=self.dats,
            delete_originals=bool(delete_originals),
            dry_run=bool(dry_run),
        )
        result = report.to_dict()
        # Recorded as an event so the History page shows the run, like every
        # other destructive operation here does.
        self.store.record(Event(
            kind="decompress", game=f"batch: {root}",
            platform="",
            detail=(f"scanned={result['scanned']} "
                    f"decompressed={result['decompressed']} "
                    f"verified={result['verified']} "
                    f"kept={result['kept']} "
                    f"failed={result['failed']} "
                    f"deleted={result['deleted']}"
                    + (" (dry run)" if dry_run else ""))))
        return result

    def clamav_status(self) -> dict:
        """Whether downloads are scanned before import, and whether clamd answers."""
        address = str(self.store.settings.get("clamav_address") or "").strip()
        out = {"configured": bool(self.store.settings.get("clamav_enabled")),
               "address": address, "ok": False, "version": "", "problem": ""}
        if out["configured"]:
            try:
                out["version"] = clamav.version(address) if address else ""
                out["ok"] = bool(address)
                out["problem"] = "" if address else "no ClamAV address set"
            except clamav.ScanUnavailable as err:
                out["problem"] = str(err)
        return out

    def _extracted_scanner(self, name: str, platform, queue_item):
        """A `staged_scan` hook for `import_rom`, or None when it is not needed.

        Runs the enabled scanners again on what an archive unpacked to, in its
        private staging folder, before anything is published. The download
        scan already judged the archive; ClamAV may skip an oversized or
        encrypted member and hash reputation never sees inside one, so the
        extracted bytes get their own verdict. Fail-closed like the download
        scan: no verdict refuses the file. An infection marks the queue row as
        the release's fault, so failed download handling replaces it.
        """
        settings = self.store.settings
        if not settings.get("scan_extracted_files", True):
            return None
        if not any(settings.get(key) for key in (
                "clamav_enabled", "scanner_defender_enabled", "scanner_mwm_enabled",
                "scanner_vt_enabled")):
            return None

        def scan_staged(path: Path) -> None:
            try:
                found, _ = scanners.scan(settings, self._env, path)
            except (scanners.ScanUnavailable, OSError) as err:
                raise ValueError(f"extracted files could not be scanned: {err}") from err
            if not found:
                return
            detail = "Malware scan after extraction: " + "; ".join(
                f"{f.signature} in {Path(f.path).name}" for f in found)
            # The failed outcome is recorded and notified once by the caller.
            if queue_item is not None:
                queue_item.release_fault = True
            raise ValueError(detail)

        return scan_staged

    @staticmethod
    def _download_stamp(path: Path) -> tuple | None:
        """A cheap mark that changes when a finished download's files do.

        The size and mtime of the path and of every entry under it: directory
        listings only, never a read of the files themselves. None, so the row
        is always processed, when the tree is too big to list cheaply.
        """
        try:
            st = path.stat()
            marks = [("", st.st_size, st.st_mtime_ns)]
            pending = [path] if path.is_dir() else []
            while pending:
                folder = pending.pop()
                with os.scandir(folder) as entries:
                    for entry in entries:
                        est = entry.stat(follow_symlinks=False)
                        rel = os.path.relpath(entry.path, path)
                        marks.append((rel, est.st_size, est.st_mtime_ns))
                        if len(marks) > ROMarr._DOWNLOAD_STAMP_MAX:
                            return None
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
        except OSError:
            return None
        return tuple(sorted(marks))

    _DOWNLOAD_STAMP_MAX = 5000

    def _forget_review_stamp(self, queue_item, path: Path) -> None:
        """Make the next sweep process this row again, as after a failed scan."""
        stamps = getattr(self, "_review_stamps", None)
        if stamps and queue_item is not None:
            stamps.pop((queue_item.download_client, queue_item.download_id,
                        queue_item.release, queue_item.game, str(path)), None)

    def _review_unchanged(self, queue_item, path: Path) -> bool:
        """Whether a row waiting for review can skip this sweep.

        True only for an import-review row with no review answer yet whose
        download looks exactly as it did last sweep. The first sweep after a
        change always runs, so a new file still gets a fresh preview.
        """
        if (queue_item is None or queue_item.state != "import-review"
                or queue_item.import_intent):
            return False
        stamps = getattr(self, "_review_stamps", None)
        if stamps is None:
            stamps = self._review_stamps = {}
        key = (queue_item.download_client, queue_item.download_id,
               queue_item.release, queue_item.game, str(path))
        stamp = self._download_stamp(path)
        if stamp is not None and stamps.get(key) == stamp:
            return True
        stamps[key] = stamp
        return False

    #: Settings that turn on a malware scanner. An unpacked repack is only
    #: ever imported after one of them has judged it.
    _SCANNER_KEYS = ("clamav_enabled", "scanner_defender_enabled",
                     "scanner_mwm_enabled", "scanner_vt_enabled")

    #: Repack unpacks that may run at once, each on its own worker thread.
    UNPACK_WORKERS = 1

    def _unpack_jobs(self) -> repack_unpack.UnpackJobs:
        """The background unpack jobs (made on first use)."""
        jobs = getattr(self, "_unpack_job_table", None)
        if jobs is None:
            jobs = self._unpack_job_table = repack_unpack.UnpackJobs(self.UNPACK_WORKERS)
        return jobs

    def _unpack_repack(self, path: Path, name: str, platform, queue_item, target_cfg, *,
                       notify=None, members=None) -> tuple:
        """Unpack a finished FitGirl or DODI repack, when the operator opted in.

        Returns `(folder, None)` to import the unpacked game folder instead of
        the download, `(None, None)` to import the download as before, or
        `(None, result)` when the import stops: the unpack is still running on
        its background worker, or every worker is busy (the download waits for
        a later sweep), an enabled scanner could not judge the unpacked files
        (it waits too), or found something in them (refused as the release's
        fault). See `repack_unpack` for how the unpack is done and what it
        cannot read.

        The unpack never runs inside the sweep: the sweep holds the collection
        lock, and an unpack can take hours. `members` limits the unpack to the
        files the download client reported.
        """
        # One snapshot for the whole unpack: a settings change made while the
        # tools run must not turn the scan below into a no-op.
        with self.store._lock:
            settings = dict(self.store.settings)
        if (not settings.get(repack_unpack.SETTING)
                or getattr(platform, "media", "") != "digital" or not path.is_dir()):
            return None, None
        if queue_item is not None and (queue_item.import_intent
                                       or queue_item.state == "import-review"):
            # Queue reviews the download as it is, the installer set, and its
            # confirmation token is over that tree. A row waiting for that
            # review, or one already confirmed, imports the installer set, so
            # the tree confirmed is always the tree imported.
            return None, None
        release = str(getattr(queue_item, "release", "") or "")
        who = repack_unpack.repacker(name, release, path.name,
                                     indexer=str(getattr(queue_item, "indexer", "") or ""))
        if who is None:
            return None, None
        game = (getattr(queue_item, "game", "") or name) if queue_item is not None else name

        def skipped(reason: str) -> tuple:
            log.info("%s was not unpacked: %s", name, reason)
            self.store.record(Event(kind="unpack", game=game, platform=platform.slug,
                                    release=release or name,
                                    detail=f"Not unpacked ({reason}); ROMarr will import "
                                           "the installer set instead"))
            return None, None

        root = platform_dir(self.library_root(target_cfg), platform,
                            layout=self.library_layout(target_cfg),
                            platform_folders=self.platform_folders(target_cfg))
        client = str(getattr(queue_item, "download_client", "") or "")
        # The client is part of the key: two clients can report the same
        # torrent, by the same id, at the same path.
        key = repack_unpack.staging_key(
            str(path), release, client, str(getattr(queue_item, "download_id", "") or ""))
        owner = (client, str(getattr(queue_item, "download_id", "") or ""), release, str(path))
        jobs = self._unpack_jobs()
        seen = getattr(self, "_unpack_seen", None)
        if seen is None:
            seen = self._unpack_seen = set()
        seen.add(key)
        if not any(settings.get(key) for key in self._SCANNER_KEYS):
            # Checked against this sweep's snapshot, so scanners turned off
            # while an unpack ran mean its files are never imported unscanned.
            # A finished job's folder is removed with this sweep's stages.
            if jobs.busy(key):
                return None, self._unpack_waiting(
                    queue_item, path, name, "unpacking the repack in the background; "
                                            "it imports on a later sweep")
            done = jobs.finish(key, owner)
            if done is not None and done.stage is not None:
                self._stage_for_removal(done.stage)
            return skipped("turn on a malware scanner first, because unpacked "
                           "files are always scanned before import")
        job = jobs.get(key, owner)
        if job is None:
            member_list = list(members) if members is not None else None
            job = jobs.start(key, owner, lambda: repack_unpack.unpack(
                path, root, key=key, name=path.name, members=member_list), stage=root / key)
            if job is None:
                return None, self._unpack_waiting(
                    queue_item, path, name, "waiting for the unpacker: another repack "
                                            "is being unpacked")
            log.info("%s: unpacking the repack in the background", name)
        if job.state == "running":
            return None, self._unpack_waiting(
                queue_item, path, name, "unpacking the repack in the background; "
                                        "it imports on a later sweep")
        # The stage the job wrote, even if the library has moved since.
        stage = job.stage or root / key

        def collect() -> None:
            """Take the job out of the table; its stage goes with this sweep."""
            jobs.finish(key, owner)
            self._stage_for_removal(stage)

        if job.state != "done" or job.folder is None:
            collect()
            return skipped(job.reason or "the unpack did not finish")
        folder = job.folder
        if queue_item is not None:
            # Reserve the row for the unpacked tree before the scan. Queue
            # refuses a confirmation while it is reserved, and one saved
            # before this point sends the row to the next sweep, so the tree
            # confirmed is always the tree imported.
            with self._lock:
                if queue_item.import_intent:
                    # The finished job is left to be reaped once no sweep
                    # asks for it again.
                    return None, self._unpack_waiting(
                        queue_item, path, name, "an import selection was saved in Queue "
                                                "during the unpack; it imports next sweep")
                self._unpack_publishing.add(id(queue_item))

        def unreserve() -> None:
            if queue_item is not None:
                with self._lock:
                    self._unpack_publishing.discard(id(queue_item))

        try:
            found, _ = scanners.scan(settings, self._env, folder)
        except (scanners.ScanUnavailable, OSError) as err:
            # Fail closed, like the download scan. The finished job keeps its
            # unpacked files, so the next sweep scans them again without
            # unpacking a second time.
            unreserve()
            reason = f"waiting for a malware scan of the unpacked files: {err}"
            log.warning("%s %s", name, reason)
            return None, self._unpack_waiting(queue_item, path, name, reason)
        collect()
        if found:
            unreserve()
            detail = "Malware scan after unpacking: " + "; ".join(
                f"{f.signature} in {Path(f.path).name}" for f in found)
            self.store.record(Event(kind="failed", game=game, platform=platform.slug,
                                    detail=detail))
            req_id = getattr(queue_item, "external_request_id", "") if queue_item is not None else ""
            (notify or self.notify)(failed(name, detail, platform=platform.slug,
                                           external_request_id=req_id))
            if queue_item is not None:
                queue_item.state = "import-failed"
                queue_item.release_fault = True
                queue_item.detail = detail
            return None, {"name": name, "ok": False, "reason": detail}
        label = {"fitgirl": "FitGirl", "dodi": "DODI"}.get(who, "FitGirl or DODI")
        self.store.record(Event(kind="unpack", game=game, platform=platform.slug,
                                release=release or name,
                                detail=f"Unpacked the {label} repack into {folder.name} "
                                       "with innoextract and scanned it"))
        return folder, None

    def _unpack_owned_stages(self) -> set[str]:
        """Unpack stages something still owns: a job, or this sweep's import."""
        jobs = getattr(self, "_unpack_job_table", None)
        owned = set(jobs.stages()) if jobs is not None else set()
        owned.update(str(Path(p)) for p in list(getattr(self, "_unpack_staging", None) or []))
        return owned

    def _stage_for_removal(self, folder: Path) -> None:
        """Remove `folder`, a consumed unpack stage, when this sweep ends."""
        staged = getattr(self, "_unpack_staging", None)
        if staged is None:
            staged = self._unpack_staging = []
        staged.append(folder)

    def _unpack_waiting(self, queue_item, path: Path, name: str, reason: str) -> dict:
        """The import result for a repack whose unpack has not finished yet.

        The row is left as it is, and the next sweep looks again.
        """
        self._forget_review_stamp(queue_item, path)
        log.debug("%s %s", name, reason)
        return {"name": name, "ok": False, "reason": reason, "waiting": True}

    @property
    def _unpack_publishing(self) -> set:
        """Queue rows a sweep is importing from their unpacked tree."""
        reserved = getattr(self, "_unpack_reserved", None)
        if reserved is None:
            reserved = self._unpack_reserved = set()
        return reserved

    def _remove_unpacked(self) -> None:
        """Remove the private folders this sweep unpacked repacks into.

        Also frees the stage of every finished unpack that no download asked
        for this sweep (its row went away, was confirmed as the installer
        set, or unpacking was turned off), and ends this sweep's reservations.
        """
        seen = getattr(self, "_unpack_seen", None) or set()
        self._unpack_seen = set()
        for stage in self._unpack_jobs().reap(seen):
            self._stage_for_removal(stage)
        with self._lock:
            self._unpack_publishing.clear()
        from .library import remove_staging
        # Removed before the list is cleared, so Health, which skips the
        # stages listed here, never sees one that nothing owns.
        for folder in list(getattr(self, "_unpack_staging", None) or []):
            remove_staging(folder)
        self._unpack_staging = []

    def _virus_check(self, path: Path, name: str, platform, queue_item, *,
                     notify=None) -> dict | None:
        """None when a finished download may be imported, else why not.

        Scanning is fail-closed: a download ClamAV could not judge waits for
        the next sweep, untouched, rather than going in unscanned. Only an
        infection marks the row, as the release's fault, so failed download
        handling replaces it.
        """
        enabled = any(self.store.settings.get(key) for key in (
            "clamav_enabled", "scanner_defender_enabled", "scanner_mwm_enabled",
            "scanner_vt_enabled"))
        if not enabled:
            return None
        try:
            found, _ = scanners.scan(self.store.settings, self._env, path)
        except (scanners.ScanUnavailable, OSError) as err:
            log.warning("%s waits for a virus scan: %s", name, err)
            label = "ClamAV" if self.store.settings.get("clamav_enabled") else "malware scanner"
            return {"name": name, "ok": False, "reason": f"waiting for {label}: {err}"}
        if not found:
            return None
        detail = "Malware scan: " + "; ".join(
            f"{f.signature} in {Path(f.path).name}" for f in found)
        self.store.record(Event(kind="failed", game=name, platform=platform.slug,
                                detail=detail))
        req_id = getattr(queue_item, "external_request_id", "") if queue_item is not None else ""
        (notify or self.notify)(failed(name, detail, platform=platform.slug,
                                       external_request_id=req_id))
        if queue_item is not None:
            queue_item.state = "import-failed"
            queue_item.release_fault = True
            queue_item.detail = detail
        return {"name": name, "ok": False, "reason": detail}

    def _nup_gate(self, path: Path, name: str, platform, queue_item, *,
                  inferred: bool, selected_primaries=None, member_paths=None) -> tuple:
        """Check a download's loose `.nup` files against its platform.

        A NUP's header is a validated table of contents, so unlike a release
        title it can be trusted. Returns `(platform, None)` to carry on, with
        the platform moved to Switch 2 when it was only inferred and a 0x04
        title says otherwise, or `(platform, result)` when the import stops:

          * an invalid NUP fails the import, but not as the release's fault --
            a truncated file looks the same as an incomplete download;
          * a Switch 2 title in a row the operator requested for Switch goes to
            review, because overriding their choice silently is worse than
            asking.

        A 0x01 title ID is never evidence: Switch 2 Editions keep their Switch
        1 base ID. Archives are not opened; their platform stands as requested.
        """
        if platform.slug not in ("switch", "switch-2"):
            return platform, None
        if member_paths is not None:
            loose = [p for p in member_paths if p.suffix.lower() == ".nup"]
        elif path.is_file():
            loose = [path] if path.suffix.lower() == ".nup" else []
        elif path.is_dir():
            loose = sorted(p for p in path.rglob("*")
                           if p.suffix.lower() == ".nup" and p.is_file())
        else:
            loose = []
        if selected_primaries is not None:
            selected = {str(primary).replace(chr(92), "/") for primary in selected_primaries}
            loose = [p for p in loose
                     if (p.relative_to(path).as_posix() if path.is_dir() else p.name) in selected]
        game = queue_item.game if queue_item is not None else name
        for nup_path in loose:
            try:
                header = nup.read_header(nup_path)
            except (nup.NupError, OSError) as err:
                detail = f"{nup_path.name} is not a valid NUP: {err}"
                self.store.record(Event(kind="failed", game=game,
                                        platform=platform.slug, detail=detail))
                if queue_item is not None:
                    queue_item.state = "import-failed"
                    queue_item.detail = detail
                return platform, {"name": name, "ok": False, "reason": detail}
            if not (header.is_switch2 and platform.slug == "switch"):
                continue
            title_id = header.primary.title_id
            if inferred:
                log.info("%s: NUP title %s is Switch 2; importing under switch-2",
                         name, title_id)
                platform = by_slug("switch-2")
                if queue_item is not None:
                    queue_item.platform = platform.slug
                continue
            detail = (f"{nup_path.name} is a Switch 2 title ({title_id}) but was "
                      "requested for Switch. Request it for Switch 2, or file it "
                      "with Manual Import, which reads the header.")
            if queue_item is not None:
                # Review rows are re-checked every sweep; record the event once.
                if (queue_item.state, queue_item.detail) != ("import-review", detail):
                    self.store.record(Event(kind="failed", game=game,
                                            platform=platform.slug, detail=detail))
                queue_item.state = "import-review"
                queue_item.detail = detail
            return platform, {"name": name, "ok": False, "reason": detail}
        return platform, None

    def import_finished(self, *, retry_failed: bool = True) -> list[dict]:
        # The source lock is held only to mark the sweep as running, never for
        # the sweep itself: a long import (client polling, copying, library
        # rescans) must not stop ordinary grabs on other clients. New source
        # jobs are refused while a sweep runs instead, so a sweep can never
        # import a torrent a source job has just claimed.
        with self._collection_lock:
            with self._collection_source_lock:
                self._import_sweeps = getattr(self, "_import_sweeps", 0) + 1
            messages = []
            try:
                return self._import_finished(retry_failed=retry_failed, messages=messages)
            finally:
                self._remove_unpacked()
                with self._collection_source_lock:
                    self._import_sweeps -= 1
                for event in (ON_FAILURE, ON_BAD_DUMP):
                    group = [message for message in messages if message.event == event]
                    if group:
                        self.notify(import_digest(group))

    def _import_finished(self, *, retry_failed: bool = True,
                         messages: list[Message] | None = None) -> list[dict]:
        """Import anything the download client has completed.

        Runs on the scheduler as well as from the Tasks page, so it has to be
        quiet about work already done: a queue item that imported (or failed
        to) is marked and skipped on later sweeps, or a one-minute timer
        would re-attempt every finished download forever and fill History
        with "already in the library". The manual button passes
        `retry_failed=True`, which clears the failure marks first -- pressing
        it after fixing a path mapping is exactly how a stuck import should
        be retried.
        """
        if retry_failed:
            with self._lock:
                for item in self.queue:
                    if item.state == "import-failed":
                        item.state = "grabbed"
            self.store.save()
        def notify(message: Message):
            if messages is not None and message.event in (ON_FAILURE, ON_BAD_DUMP):
                messages.append(message)
            else:
                self.notify(message)

        results = []
        compression_candidates = []
        finished = []
        for client in self.clients:
            if not getattr(client, "configured", True):
                continue
            try:
                if isinstance(client, QBittorrent) or getattr(client, "supports_selective", False):
                    finished.extend(dict(row, _romarr_client=client)
                                    for row in client.selective_completed(list(self.queue), ownership=self._retained_owners()))
                finished.extend(dict(row, _romarr_client=client)
                                for row in client.completed())
            except Exception as err:
                # One unreachable client must not stop the others importing.
                log.warning("%s completed() failed: %s", getattr(client, "name", client), err)
        for torrent in finished:
            if self._is_source_torrent(torrent.get("_romarr_client"), torrent):
                continue
            name = torrent.get("name", "")
            platform = None
            platform_inferred = False
            queue_item = None
            source_client = torrent.get("_romarr_client")
            client_id = str(
                getattr(source_client, "romarr_id", "")
                or getattr(source_client, "config_id", "")
                or torrent.get("_romarr_client_id")
                or ""
            )
            client_protocol = str(getattr(source_client, "protocol", "") or "")
            with self._lock:
                match = match_queue_item(
                    self.queue,
                    torrent,
                    client_id=client_id,
                    client_protocol=client_protocol,
                )
                if match is not None:
                    queue_item = match
                    if match.state not in ("imported", "import-failed"):
                        platform = resolve(match.platform) if match.platform else None
                        if platform is None:
                            # Fallback for legacy Any-platform grabs queued with
                            # an empty platform string (#109).
                            inferred = infer_platform(Release(
                                title=name or match.release or match.game,
                                download_url="",
                                size=int(torrent.get("size") or match.size or 0),
                                seeders=0,
                                indexer=match.indexer,
                                categories=(),
                                protocol="torrent",
                            ))
                            if inferred is not None:
                                platform = inferred
                                platform_inferred = True
            if queue_item is not None and queue_item.state in ("imported", "import-failed"):
                continue
            if platform is None:
                warned = getattr(self, "_warned_unmatched", None)
                if warned is None:
                    warned = set()
                    self._warned_unmatched = warned
                if queue_item is not None:
                    wkey = ("no-platform", name)
                    if wkey not in warned:
                        warned.add(wkey)
                        log.warning(
                            "completed download %r matched queue row for %r "
                            "with no platform set; import skipped",
                            name, queue_item.game)
                    continue
                category = str(torrent.get("category") or "")
                romarr_categories = {
                    str(getattr(getattr(client, "_config", None), "category", ""))
                    for client in self.clients
                }
                if category and category in romarr_categories:
                    wkey = (name, category)
                    if wkey not in warned:
                        warned.add(wkey)
                        log.warning("completed download %r in category %r could "
                                    "not be matched to a ROMarr queue row; import "
                                    "skipped", name, category)
                continue
            if torrent.get("_romarr_selection_error") and queue_item is not None:
                detail = str(torrent["_romarr_selection_error"])
                queue_item.state = "import-review"
                queue_item.detail = detail
                self.store.record(Event(kind="failed", game=queue_item.game,
                                        platform=platform.slug, detail=detail))
                results.append({"name": name, "ok": False, "reason": detail})
                continue
            # The client reports the path IT sees. Mapped only after matching a
            # pending queue row so already-imported or foreign downloads do not
            # trigger path mapping logs on every sweep (#110).
            source_client = torrent.get("_romarr_client")
            raw_download_path = str(torrent.get("content_path") or torrent.get("save_path") or "")
            client_maps = self._path_mappings_for(source_client, raw_download_path)
            path = map_remote_path(raw_download_path, client_maps)
            members = None
            if (queue_item is not None and (
                    queue_item.file_selection_required
                    or queue_item.selected_file
                    or "minerva" in queue_item.indexer.lower())
                    and not getattr(source_client, "selects_collection_files", False)):
                try:
                    path = selected_import_path(
                        queue_item, torrent, source_client, client_maps)
                except (TypeError, ValueError, OSError, requests.RequestException) as err:
                    detail = f"selected collection file needs review: {err}"
                    queue_item.state = "import-failed"
                    queue_item.detail = detail
                    self.store.record(Event(kind="failed", game=queue_item.game,
                                            platform=platform.slug, detail=detail))
                    results.append({"name": name, "ok": False, "reason": detail})
                    continue
            else:
                try:
                    members = mapped_download_members(path, torrent, client_maps)
                except (TypeError, ValueError, OSError, RuntimeError) as err:
                    detail = f"could not inspect download members: {err}"
                    if queue_item is not None:
                        queue_item.state = "import-failed"
                        queue_item.detail = detail
                    self.store.record(Event(kind="failed", game=queue_item.game if queue_item else name,
                                            platform=platform.slug, detail=detail))
                    results.append({"name": name, "ok": False, "reason": detail})
                    continue
            if self._review_unchanged(queue_item, path):
                # Waiting on a person in Queue, and nothing on disk moved: the
                # preview, virus scan and archive reads would only repeat the
                # same answer every sweep, which over a NAS is the whole
                # download read once a minute (#545).
                continue
            refused = self._virus_check(path, name, platform, queue_item, notify=notify)
            if refused is not None:
                # A scan that could not run must be retried next sweep.
                self._forget_review_stamp(queue_item, path)
                if platform_inferred and queue_item is not None and queue_item.state == "import-failed":
                    queue_item.platform = platform.slug
                results.append(refused)
                continue
            # A reviewed selection is validated below before its NUPs are gated.
            if not (queue_item and queue_item.import_intent):
                platform, held = self._nup_gate(path, name, platform, queue_item,
                                                inferred=platform_inferred, member_paths=members)
                if held is not None:
                    if platform_inferred and queue_item is not None:
                        queue_item.platform = platform.slug
                    results.append(held)
                    continue
            if platform_inferred and queue_item is not None:
                queue_item.platform = platform.slug
            # Which library this platform belongs to. A platform rule wins over
            # the default, so "PSX goes to Gaseous" is one row in the Libraries
            # page rather than a second ROMarr.
            target = self.library_for(platform.slug)
            if target is None:
                # Nothing to import into. Recorded rather than skipped: a
                # finished download with nowhere to go is a configuration
                # problem somebody can fix, and silence would leave a download
                # that completed and simply never appeared.
                detail = "no library configured to import into"
                self.store.record(Event(kind="failed", game=name,
                                        platform=platform.slug, detail=detail))
                results.append({"name": name, "ok": False, "reason": detail})
                if queue_item is not None:
                    queue_item.state = "import-failed"
                continue
            target_cfg, target_lib = target
            label = target_cfg.get("name") or getattr(target_lib, "name", "library")

            # A FitGirl or DODI repack, with the unpacker turned on, becomes
            # its unpacked game folder from here on. When it cannot be
            # unpacked the download is imported as the installer set it is.
            unpacked, refused = self._unpack_repack(path, name, platform, queue_item,
                                                    target_cfg, notify=notify, members=members)
            if refused is not None:
                results.append(refused)
                continue
            if unpacked is not None:
                path, members = unpacked, None

            target_folders = self.platform_folders(target_cfg)
            selected_primaries = None
            bundle_routes = None
            if queue_item is not None and path.exists():
                from .import_intent import (package_destinations, preview_import, queue_identity,
                                            reviewed_roles, reviewed_selection)
                from .romm_bundle import decorate_preview, route_selection
                from .library import MissingArchiveTool, UnsupportedNestedArchive
                import zipfile
                import subprocess
                try:
                    preview = preview_import(path, platform, self.library_root(target_cfg),
                                             layout=self.library_layout(target_cfg),
                                             platform_folders=target_folders,
                                             queue_identity=queue_identity(queue_item),
                                             member_paths=members,
                                             switch_extras=bool(self.store.settings.get("switch_attach_extras", True)),
                                             package_folders=self._package_folders(target_cfg),
                                             game_title=getattr(queue_item, "game", "") or "",
                                             package_roles=reviewed_roles(queue_item.import_intent) or None,
                                             selected_primaries=reviewed_selection(queue_item.import_intent))
                    preview = decorate_preview(preview, platform, self.library_root(target_cfg),
                                               kind=target_cfg.get("type", ""), layout=self.library_layout(target_cfg),
                                               platform_folders=target_folders, translation=is_translation(name))
                except (OSError, ValueError, RuntimeError, MissingArchiveTool,
                        UnsupportedNestedArchive,
                        zipfile.BadZipFile, subprocess.SubprocessError) as exc:
                    # A bad archive or unsupported nesting belongs to this row,
                    # not to every completed job behind it. Never attribute an
                    # importer capability limitation as a release fault (#382).
                    queue_item.state = "import-failed"
                    queue_item.release_fault = False
                    queue_item.detail = f"could not preview import: {exc}"
                    self.store.record(Event(kind="failed", game=queue_item.game,
                                            platform=platform.slug, detail=queue_item.detail))
                    results.append({"name": name, "ok": False, "reason": queue_item.detail})
                    continue
                intent = queue_item.import_intent
                if unpacked is not None and preview["requires_review"] and not intent:
                    # Queue reviews and tokens the download as it is, the
                    # installer set (see _unpack_repack), so an unpacked tree
                    # is never what a review confirms. The row goes to review
                    # without this preview; the next sweep previews the
                    # download itself, and that is what Queue confirms and
                    # what imports.
                    queue_item.import_preview = {}
                    queue_item.state = "import-review"
                    queue_item.detail = ("Review the download in Queue before importing; "
                                         "it imports as the installer set")
                    results.append({"name": name, "ok": False, "reason": queue_item.detail})
                    continue
                if (preview["requires_review"] and not intent) or (intent and intent.get("token") != preview["token"]):
                    queue_item.import_preview = preview
                    queue_item.state = "import-review"
                    queue_item.detail = "Review bundle contents in Queue before importing"
                    results.append({"name": name, "ok": False, "reason": queue_item.detail})
                    continue
                if intent and intent.get("package_destinations") and (
                        package_destinations(preview, intent) != intent["package_destinations"]):
                    queue_item.import_preview = preview
                    queue_item.state = "import-review"
                    queue_item.detail = "Reviewed destinations changed; review the bundle again"
                    results.append({"name": name, "ok": False, "reason": queue_item.detail})
                    continue
                if intent:
                    selected_primaries = [c["primary"] for c in intent["choices"]]
                    if intent.get("routes"):
                        try:
                            bundle_routes = route_selection(preview, intent)
                            if bundle_routes != intent["routes"]:
                                raise ValueError("Reviewed destination routes changed")
                        except ValueError as exc:
                            queue_item.state = "import-review"
                            queue_item.detail = str(exc)
                            results.append({"name": name, "ok": False, "reason": str(exc)})
                            continue

            package_roles = None
            if selected_primaries is not None and queue_item is not None:
                package_roles = reviewed_roles(queue_item.import_intent)
            if selected_primaries is not None:
                platform, held = self._nup_gate(
                    path, name, platform, queue_item, inferred=False,
                    selected_primaries=selected_primaries, member_paths=members)
                if held is not None:
                    results.append(held)
                    continue

            from .library import UnsupportedNestedArchive
            try:
                outcomes = import_rom(
                    path, platform, self.library_root(target_cfg),
                    dats=self.dats,
                    require_verified=self._require_verified_import(platform),
                    disc_client=self._disc_match_client(platform.slug),
                    rename=bool(self.store.settings.get("rename_on_import", True)),
                    # A private unpack folder is linked, not copied: nothing else
                    # writes to it and it is removed after the sweep.
                    prefer_hardlinks=(unpacked is not None
                                      or bool(self.store.settings.get("prefer_hardlinks", False))),
                    switch_extras=bool(self.store.settings.get("switch_attach_extras", True)),
                    package_folders=self._package_folders(target_cfg),
                    game_title=getattr(queue_item, "game", "") or "",
                    package_roles=package_roles,
                    layout=self.library_layout(target_cfg),
                    translation=is_translation(name),
                    platform_folders=target_folders,
                    member_paths=members,
                    staged_scan=self._extracted_scanner(name, platform, queue_item),
                    **self._import_hash_options(),
                    **({"selected_primaries": selected_primaries} if selected_primaries is not None else {}),
                    **({"bundle_routes": bundle_routes} if bundle_routes is not None else {}))
            except UnsupportedNestedArchive as exc:
                game_title = (queue_item.game if queue_item and getattr(queue_item, "game", "") else name)
                detail = f"unsupported nested archive: {exc}"
                self.store.record(Event(kind="failed", game=game_title,
                                        platform=platform.slug, detail=detail))
                results.append({"name": name, "ok": False, "reason": detail, "library": label})
                if queue_item is not None:
                    queue_item.state = "import-failed"
                    queue_item.release_fault = False
                    queue_item.detail = detail
                continue
            game_title = (queue_item.game if queue_item and getattr(queue_item, "game", "") else name)
            if not path.exists() and (not outcomes or not any(o.ok for o in outcomes)):
                client_label = (
                    getattr(source_client, "romarr_name", "")
                    or getattr(source_client, "display_name", "")
                    or getattr(source_client, "name", "")
                    or "download client"
                )
                raw_hint = (
                    f" (reported by {client_label} as {raw_download_path})"
                    if raw_download_path and str(path) != raw_download_path
                    else f" (reported by {client_label})"
                )
                detail = (
                    f"Download path not found by ROMarr: {path}{raw_hint}. "
                    "Mount this client's download folder into ROMarr and set "
                    "Remote Path / Local Path on that download client (or in "
                    "Settings → Media Management → Remote path mappings)."
                )
                log.warning("import skipped for %s: %s", name, detail)
                self.store.record(Event(kind="failed", game=game_title,
                                        platform=platform.slug, detail=detail))
                results.append({"name": name, "ok": False,
                                "reason": detail, "library": label})
                if queue_item is not None:
                    queue_item.state = "import-failed"
                    queue_item.release_fault = False
                    queue_item.detail = detail
                continue
            if not outcomes:
                self.store.record(Event(kind="failed", game=game_title,
                                        platform=platform.slug,
                                        detail="no ROMs found in download"))
                results.append({"name": name, "ok": False,
                                "reason": "no ROMs found", "library": label})
                if queue_item is not None:
                    queue_item.state = "import-failed"
                    # The one import failure that is the release's doing: it
                    # downloaded fine and held no game. A path that does not
                    # exist or a full disc is the install's problem and must
                    # not cost the release a place on the blocklist.
                    queue_item.release_fault = True
                continue

            outcomes = confirm_in_library(outcomes, self.library_root(target_cfg))
            if str((target_cfg or {}).get("type") or "").lower() == "gamevault":
                outcomes = gamevault.rename_outcomes(
                    outcomes, platform.slug,
                    getattr(queue_item, "game", "") or name, release=name)
            all_ok = all(o.ok for o in outcomes)
            fulfils_base = not (queue_item and queue_item.import_intent.get("existing_game"))
            req_id = getattr(queue_item, "external_request_id", "") if queue_item is not None else ""
            imported_assets = tuple(str(o.destination) for o in outcomes if o.ok and getattr(o, "destination", None))
            dat_loaded = self._dat_entry_for(platform) is not None
            for outcome in outcomes:
                if outcome.ok:
                    if outcome.sha1:
                        self._index_hash(outcome.verification, platform.slug, game_title,
                                         outcome.destination, sha1=outcome.sha1)
                        self._identify_after_import(outcome.verification, platform.slug, game_title,
                                                    outcome.destination, target_cfg)
                    if (platform.slug == "switch" and self.store.settings.get("compress_switch_imports")
                            and (queue_item is None or all_ok)):
                        compression_candidates.append((outcome.destination, platform.slug, game_title, target_cfg))
                    unverified = _verification_note(outcome.verification) if dat_loaded else ""
                    self.store.record(Event(kind="imported", game=game_title,
                                            platform=platform.slug, release=name,
                                            library=label,
                                            detail=(f"{outcome.destination} ({outcome.import_method or 'copy'}) "
                                                    f"{outcome.fallback_reason}{unverified}")))
                    if all_ok and fulfils_base:
                        notify(imported(game_title, platform.slug, outcome.verification,
                                        external_request_id=req_id, assets=imported_assets))
                else:
                    self.store.record(Event(kind="failed", game=game_title,
                                            platform=platform.slug,
                                            detail=outcome.reason))
                    notify(failed(game_title, str(outcome.reason),
                                  platform=platform.slug, external_request_id=req_id))
            if queue_item is not None:
                # Marked so the scheduled sweep never re-attempts it; the
                # Tasks page button clears failure marks to retry.
                queue_item.state = "imported" if all_ok else "import-failed"
                if all_ok:
                    queue_item.imported_at = now_iso()
                if all_ok and dat_loaded:
                    notes = {_verification_note(o.verification).strip(" —")
                             for o in outcomes if o.ok} - {""}
                    if notes:
                        queue_item.detail = "; ".join(sorted(notes))
            if all_ok and queue_item is not None:
                # If this was a partial collection grab (e.g. MiNERVA selective grab with qbit-tag:),
                # clean up the partial collection torrent and its files from the client so it does not
                # block subsequent grabs from the same collection (#115).
                shared_collection = bool(queue_item.selected_file) and sum(
                    bool(q.selected_file) and q.download_client == queue_item.download_client
                    and q.selected_file.get("hash") == queue_item.selected_file.get("hash")
                    for q in self.queue) > 1
                if (not shared_collection and not queue_item.import_intent
                        and not self.store.settings.get("retain_downloads_after_import", True)
                        and str(queue_item.download_id or "").startswith(("qbit-tag:", "mdm-tag:", "mdm-remote:"))):
                    for client in self.clients:
                        client_id = str(getattr(client, "romarr_id", "")
                                        or getattr(client, "config_id", ""))
                        if source_client is not client and (
                                not queue_item.download_client
                                or client_id != str(queue_item.download_client)):
                            continue
                        remover = getattr(client, "remove_download", None)
                        if callable(remover):
                            try:
                                remover(queue_item.download_id, delete_files=True)
                            except Exception as err:
                                log.warning("could not clean up collection torrent %r: %s",
                                            queue_item.download_id, err)
            if all_ok:
                kind = "romm_import" if isinstance(target_lib, Romm) else "import"
                self.discord_bot.publish(kind, game_title, platform.slug)
                if self.store.settings.get("rescan_after_import", True):
                    self._rescan_library(target_lib, target_cfg, platform.slug,
                                         platform_folders=target_folders)
                # The absolute destinations this release was imported to.
                # Cartridge streams them back to the player; external
                # platforms poll the assets endpoint.
                if queue_item is not None:
                    imported_paths = [str(o.destination) for o in outcomes if o.ok]
                    if imported_paths:
                        queue_item.imported_paths = imported_paths
                        if queue_item.external_request_id and fulfils_base:
                            self.store.update_seerr_request(
                                queue_item.external_request_id,
                                assets=imported_paths,
                                status="available")
                pending = self._pending_parts(queue_item, platform)
                for w in (list(self.store.wanted) if fulfils_base else []):
                    if w.platform != platform.slug:
                        continue
                    wanted_key = _title_key(w.game)
                    if not wanted_key:
                        continue
                    # A wanted title may not substring-match the release it
                    # arrived under (punctuation, region tags, or a short
                    # IGDB/GG title versus the full no-intro name). What the
                    # bytes *are* is known by hash verification, so match the
                    # wanted title against the verified identities as well as
                    # the client-reported download name.
                    if any(_titles_are_same(w.game, identity)
                           for identity in _fulfil_identities(name, outcomes)):
                        self.store.fulfil(w.game, w.platform)
                self._settle_parts(queue_item, platform, outcomes, pending)
                self._retain_updates(queue_item.game, platform, outcomes, label)
                # Close the aliasing gap on this platform: drop wanted titles
                # that are already present and verified in the library but were
                # never fulfilled (word-order/alias titles, pre-existing stale
                # entries). Gated by setting so the hash walk can be disabled.
                if fulfils_base and self.store.settings.get("reconcile_after_import", True):
                    try:
                        self.reconcile_platform(platform.slug)
                    except Exception:  # noqa: BLE001
                        log.warning("reconcile after import failed for %s",
                                    platform.slug, exc_info=True)
            results.append({"name": name, "ok": all_ok,
                            "reason": "" if all_ok else next((str(o.reason) for o in outcomes if not o.ok), ""),
                            "library": label, "transfers": [{"method": o.import_method, "fallback_reason": o.fallback_reason} for o in outcomes if o.ok],
                            "verification": [getattr(o.verification, "status", "unknown") for o in outcomes]})
        # Save the import paths before a worker can replace their files. A
        # partial queue-backed import publishes no paths, so it waits for retry.
        try:
            self.store.save(raise_on_error=bool(compression_candidates))
        except OSError:
            log.warning("compress: import state could not be saved; keeping originals")
        else:
            for candidate in compression_candidates:
                self._compress_after_import(*candidate)
        return results


# -- HTTP ------------------------------------------------------------------

def integration_view(row: SeerrRequest) -> dict:
    """One integration request as the external platform reads it."""
    return {"request_id": row.external_request_id, "name": row.name or row.game,
            "platform": row.platform, "status": row.status,
            "assets": list(row.assets), "error": row.error}


def confirm_in_library(outcomes, library_root) -> list:
    """Keep an import's "ok" only for files that really landed in the library.

    A row once recorded `imported` while its path pointed into the download
    folder; when that file was cleaned up the game was silently gone and
    Wanted never fetched it again (#225). An outcome whose destination is
    missing, or resolves outside the library root, becomes a failure with a
    reason instead.
    """
    from dataclasses import replace

    root = Path(library_root).resolve()
    confirmed = []
    for outcome in outcomes:
        if outcome.ok:
            destination = Path(outcome.destination) if outcome.destination else None
            if destination is None or not destination.exists():
                outcome = replace(outcome, ok=False,
                                  reason="imported file not found at its destination")
            else:
                try:
                    destination.resolve().relative_to(root)
                except ValueError:
                    outcome = replace(outcome, ok=False,
                                      reason=f"import destination {destination} is outside "
                                             f"the library folder {root}")
        confirmed.append(outcome)
    return confirmed


def has_unsafe_path_segments(path: str) -> bool:
    """Whether a request path could step outside the prefix it appears to be under.

    Open prefixes such as /assets/ are matched on the raw path, but HTTP
    clients and upstream servers resolve dot-segments, so `/assets/../api/x`
    passes a prefix check here and arrives upstream as `/api/x`. Decode a few
    rounds first so `%2e%2e` and `%252e` cannot hide a `..`, and treat a
    backslash or NUL as hostile because some servers read them as separators.
    """
    seen = str(path or "").split("?", 1)[0].split("#", 1)[0]
    for _ in range(3):
        decoded = unquote(seen)
        if decoded == seen:
            break
        seen = decoded
    if "\\" in seen or "\x00" in seen:
        return True
    return any(segment in (".", "..") for segment in seen.split("/"))


def is_portal_asset(path: str) -> bool:
    """Whether `path` is a static asset or manifest requested by the embedded portal shell."""
    if path.startswith(("/assets/", "/_next/", "/_app/", "/static/", "/emulatorjs/", "/web/")):
        return True
    if path in ("/site.webmanifest", "/manifest.webmanifest", "/manifest.json",
                "/apple-touch-icon.png", "/safari-pinned-tab.svg",
                "/favicon-32x32.png", "/favicon-16x16.png",
                "/android-chrome-192x192.png", "/android-chrome-512x512.png",
                "/sw.js", "/GGR_Logo.webp"):
        return True
    if path.startswith("/workbox-"):
        return True
    return False


def is_portal_subpath(path: str) -> bool:
    """Whether `path` is a static asset or library-API subresource requested by the embedded portal shell."""
    if is_portal_asset(path):
        return True
    if path.startswith(("/api/config", "/api/users", "/api/heartbeat",
                        "/api/roms", "/api/collections", "/api/firmware",
                        "/api/devices", "/api/token", "/api/oauth",
                        "/api/stats", "/api/tasks", "/api/playlists",
                        "/api/saves", "/api/states", "/api/screenshots",
                        "/api/platforms/", "/api/platform", "/api/activity",
                        "/api/client_tokens", "/api/client-tokens", "/api/auth/device",
                        "/api/search/cover", "/api/search",
                        "/api/play_sessions",
                        "/api/recommendations", "/api/music", "/api/sync",
                        "/api/feeds", "/api/logs", "/api/export",
                        "/api/netplay", "/api/permissions", "/api/memory_cards",
                        "/api/streaming", "/api/login", "/api/logout",
                        "/ws/", "/socket.io/", "/netplay")):
        return True
    if (path.startswith((
            "/rom/", "/platform/", "/console/",
            "/web/", "/System/", "/Users/", "/Branding/", "/Items/",
            "/Library/", "/Sessions/", "/DisplayPreferences/", "/Plugins/",
            "/QuickConnect/", "/Localization/", "/UserViews", "/Shows/",
            "/Movies/", "/Audio/", "/Videos/", "/Images/", "/jellyemu/",
            "/emby/", "/socket", "/Playback/", "/Search/", "/Genres/",
            "/Studios/", "/Persons/", "/Artists/", "/MusicGenres/",
            "/Playlists/", "/UserImage", "/UserItems/"))
            or path in ("/collections", "/stats", "/activity", "/web", "/Items")):
        return True
    return False


def _session_cookie(token: str, seconds: int) -> str:
    """The session Set-Cookie value, its flags stated once.

    `token` is what `Auth.issue_session` signed: base64url claims and a hex
    signature, so it never holds a separator or a line break. HttpOnly so a
    script cannot read it; SameSite=Strict so another site cannot ride it;
    Path=/ so it covers the API. Not Secure: ROMarr is normally plain http
    on a LAN, and a Secure cookie would simply never be stored there.
    """
    return (f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; "
            f"Path=/; Max-Age={seconds}")


_GZIP_MIN_BYTES = 1024
_GZIP_MEDIA_TYPES = frozenset({
    "text/html",
    "application/json",
    "text/css",
    "text/javascript",
    "application/javascript",
    "text/plain",
    "image/svg+xml",
    "application/xml",
})


def _accepts_gzip(header_value: str | None) -> bool:
    """Return True when Accept-Encoding allows gzip (respecting q=0)."""
    if not header_value:
        return False
    for item in header_value.split(","):
        parts = [part.strip() for part in item.split(";") if part.strip()]
        if not parts or parts[0].lower() != "gzip":
            continue
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
        return q > 0.0
    return False


def make_handler(service: ROMarr):
    """Build the HTTP request handler class bound to `service`."""
    class Handler(BaseHTTPRequestHandler):
        """HTTP handler serving the ROMarr UI and REST API endpoints."""
        server_version = "ROMarr"
        _is_portal_subpath = staticmethod(is_portal_subpath)

        def _soundtrack_reply(self, fn):
            """Run a soundtrack call and turn its failures into plain JSON replies.

            Nothing here echoes a request header or a login: RomM errors are
            reduced to a class name or the status RomM gave.
            """
            try:
                return self._json(200, fn())
            except LookupError as exc:
                return self._json(404, {"error": str(exc)})
            except soundtracks_mod.JobBusy as exc:
                return self._json(409, {"error": str(exc)})
            except soundtracks_mod.AlreadyStored as exc:
                return self._json(409, {"error": str(exc), "held_by": exc.holders})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            except RuntimeError as exc:
                return self._json(409, {"error": str(exc)})
            except soundtracks_mod.RommError as exc:
                return self._json(502, {"error": f"RomM answered {exc.status}"})
            except requests.RequestException as exc:
                return self._json(502, {"error": f"could not reach the source or RomM ({exc.__class__.__name__})"})


        def _send(self, code: int, body: bytes, content_type: str, headers=()):
            """Answer with `body`; `headers` are extra (name, value) pairs."""
            media_type = content_type.split(";", 1)[0].strip().lower()
            header_list = list(headers)
            lower_names = {name.lower() for name, _ in header_list}

            if media_type == "text/html" and "cache-control" not in lower_names:
                header_list.append(("Cache-Control", "no-store"))
                lower_names.add("cache-control")

            req_headers = getattr(self, "headers", None)
            accept_encoding = req_headers.get("Accept-Encoding", "") if req_headers else ""
            if (
                code != 206
                and len(body) >= _GZIP_MIN_BYTES
                and media_type in _GZIP_MEDIA_TYPES
                and "content-encoding" not in lower_names
                and "content-range" not in lower_names
                and _accepts_gzip(accept_encoding)
            ):
                body = gzip.compress(body, compresslevel=6)
                header_list.append(("Content-Encoding", "gzip"))
                lower_names.add("content-encoding")
                updated_vary = False
                for idx, (name, value) in enumerate(header_list):
                    if name.lower() == "vary":
                        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
                        if "accept-encoding" not in tokens:
                            merged = f"{value}, Accept-Encoding" if value.strip() else "Accept-Encoding"
                            header_list[idx] = (name, merged)
                        updated_vary = True
                        break
                if not updated_vary:
                    header_list.append(("Vary", "Accept-Encoding"))

            self.send_response(code)
            self.send_header("Content-Type", content_type)
            for name, value in header_list:
                if "\r" in value or "\n" in value:
                    raise ValueError(f"line break in the {name} header")
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Navigation can cancel an in-flight fetch before its reply.
                self.close_connection = True

        def _send_peer_file(self, fpath: Path, plat_slug: str):
            """Stream one shared file to a peer, honouring `Range` and `If-Range`.

            The `ETag` changes whenever the file may have, and a resume that
            carries a stale one gets the whole file back rather than the rest
            of a different file -- which is what keeps a resumed transfer
            from splicing two versions together.
            """
            from .peer_transfer import etag

            size = fpath.stat().st_size
            tag = etag(fpath)
            start, end = 0, size - 1
            status = 200
            rng = self.headers.get("Range", "")
            if_range = self.headers.get("If-Range", "")
            if if_range and if_range != tag:
                rng = ""
            if rng.startswith("bytes=") and size > 0:
                part = rng[6:].split(",", 1)[0].strip()
                a, sep, b = part.partition("-")
                if sep:
                    try:
                        if not a and b:
                            suffix = int(b)
                            if suffix > 0:
                                start = max(0, size - suffix)
                                end = size - 1
                                status = 206
                        elif a:
                            start = int(a)
                            end = min(int(b), size - 1) if b else size - 1
                            if 0 <= start <= end < size:
                                status = 206
                            else:
                                start, end = 0, size - 1
                    except ValueError:
                        start, end = 0, size - 1
            length = max(0, end - start + 1) if size > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", tag)
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            safe_disp = fpath.name.replace('"', "_").replace("\r", "").replace("\n", "")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_disp}"')
            self.send_header("X-ROMarr-Filename", safe_disp)
            self.send_header("X-ROMarr-Platform", plat_slug)
            self.end_headers()
            with fpath.open("rb") as handle:
                if start:
                    handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            return None

        def _json(self, code: int, payload):
            self._send(code, json.dumps(payload).encode(), "application/json")

        def _install_hub_source(self, url: str):
            try:
                got = check_source(url, service.store.settings.get("plugin_hosts") or None)
            except ValueError:
                return self._json(400, {
                    "ok": False, "error": "That repository URL is not valid. Check the address and try again."})
            if not got.ok:
                return self._json(400, {"ok": False, "error": got.reason})
            parsed = urlparse(got.url)
            if parsed.username or parsed.password:
                return self._json(400, {
                    "ok": False,
                    "error": "Use a repository URL without a username or password."})
            result = dict(hub.install(got.url))
            if not result.get("ok"):
                result["error"] = (result.get("error") or result.get("err")
                                   or result.get("reason")
                                   or "The plugin could not be installed. Check ROM Hub availability and try again.")
            return self._json(200 if result.get("ok") else 500, result)

        def _chat_identity(self) -> str:
            """Whose chat history this request reads: the SSO or OIDC account, else the owner."""
            if service.sso is not None:
                identity = service.sso.identify(self.headers, peer=self.client_address[0])
                if identity.ok and identity.user:
                    return "sso:" + identity.user
            cookies = parse_cookies(self.headers.get("Cookie", ""))
            subject = service.auth.session_subject(cookies.get(SESSION_COOKIE))
            return "oidc:" + subject if subject else "owner"

        def _chat_stream(self, events):
            """Stream chat events as newline-delimited JSON, flushing each one."""
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                for event in events:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                close = getattr(events, "close", None)
                if close is not None:
                    close()

        def _cloud_post(self, path: str, length: int):
            """POST /api/v1/cloud/*: a bounded JSON body, then cloud storage."""
            from .cloud_routes import post as cloud_post
            if length < 0 or length > 65536:
                self.close_connection = True
                return self._json(413, {"error": "Cloud request exceeds 64 KiB"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid json"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "Send a JSON object"})
            code, payload = cloud_post(service, path, body)
            return self._json(code, payload)

        def _handheld_post(self, path: str, length: int):
            """POST to Handheld Sync or the built-in plugin switch: a bounded JSON body."""
            from .handheld_routes import builtin_toggle
            from .handheld_routes import post_route as handheld_post
            # A pasted game list for the import tool can run to megabytes.
            limit = 4 * 1024 * 1024 if path == "/api/v1/handheld/tools" else 65536
            if length < 0 or length > limit:
                self.close_connection = True
                return self._json(413, {"error": "Handheld Sync request is too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid json"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "Send a JSON object"})
            if path == "/api/v1/plugins/builtin/toggle":
                code, payload = builtin_toggle(service, body)
            else:
                code, payload = handheld_post(service, path, body)
            return self._json(code, payload)

        def _chat_post(self, path: str, length: int):
            """POST /api/v1/chat*: a bounded JSON body, then the chat agent."""
            from . import chat_agent
            if length < 0 or length > 65536:
                self.close_connection = True
                return self._json(413, {"error": "Chat request exceeds 64 KiB"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "invalid json"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "Send a JSON object"})
            if path == "/api/v1/chat/config":
                try:
                    return self._json(200, chat_agent.save_config(service, body))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if path == "/api/v1/chat/models":
                return self._json(200, chat_agent.models(service, body))
            if path == "/api/v1/chat/test":
                return self._json(200, chat_agent.test(service, body))
            if path == "/api/v1/chat/confirm":
                if not isinstance(body.get("approve"), bool) or not isinstance(body.get("id"), str):
                    return self._json(400, {"error": "id and a boolean approve are required"})
                return self._chat_stream(chat_agent.confirm(
                    service, self._chat_identity(), body["id"], body["approve"]))
            if not isinstance(body.get("message"), str):
                return self._json(400, {"error": "message is required"})
            return self._chat_stream(chat_agent.chat(service, self._chat_identity(), body["message"]))

        def _guard(self, handler):
            """Turn an unhandled failure into a reply instead of a dead socket.

            Without this, an exception propagates to BaseHTTPRequestHandler,
            which logs a traceback and closes the connection having sent
            nothing. The caller sees no status code at all -- curl reports 000 --
            so there is nothing to search for and no way to tell a crash from a
            network problem. A search that exceeded Prowlarr's 60s timeout did
            exactly this.

            Extended past the two verbs it was written for: a PUT that saves
            settings and a DELETE that removes a library can fail the same way,
            and a dead socket is no more diagnosable there.
            """
            try:
                return handler()
            except Exception as exc:
                log.exception("%s %s failed", self.command,
                              redact_query_credentials(self.path))
                return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

        #: Paths that answer without a credential, and nothing else.
        #:
        #: `/` is the UI shell, which holds no data and is where somebody logs
        #: in. `/api/v1/login` is how they do it. `/api/health` is the
        #: container's HEALTHCHECK, which has no credential to offer -- it
        #: answers, but see `_get`: unauthenticated it returns one bit rather
        #: than the library paths and client URLs it used to hand out for free.
        # `/login` renders the sign-in screen and `/api/v1/setup` performs the
        # first-run claim, so both have to answer somebody with no credential
        # -- that is the entire point of them. `/setup` guards itself: it
        # refuses once the install is claimed.
        #: Reachable without the session cookie. The Steam return is here
        #: because it CANNOT carry one: it arrives as a cross-site redirect
        #: from Steam and the cookie is SameSite=Strict. Its single-use,
        #: short-lived `state` -- minted by an authenticated request -- is
        #: what authorises it instead.
        #: `/link` is where an invitation link lands. It is open because the
        #: person opening it is somebody else's operator with no account
        #: here -- that is the entire situation. It answers with a CONSTANT:
        #: it takes no parameters, reads no invitation, touches no state and
        #: returns identical bytes to every caller. The invitation id is in
        #: the URL fragment, which never reaches this server at all.
        # /api/v1/cloud/oauth/callback: a provider's redirect is a cross-site
        # top-level GET, so the SameSite=Strict session cookie never comes
        # with it. The pending sign-in's single-use, unguessable state is
        # what authorises it, and the handler accepts nothing else.
        OPEN_PATHS = ("/", "/login", "/link", "/api/health", "/api/v1/login",
                      "/api/v1/cloud/oauth/callback",
                      "/api/v1/setup", "/api/v1/connect/steam/return",
                      # The OIDC round trip: /oidc/login starts it (no session
                      # yet — that is the point), and /oidc/callback arrives as
                      # a cross-site redirect from the IdP, which the
                      # SameSite=Strict session cookie deliberately does not
                      # ride. Its own credentials are the state/nonce/PKCE
                      # cookies (SameSite=Lax, short-lived) and the code the
                      # IdP issued; see oidc.py.
                      "/oidc/login", "/oidc/callback",
                      # Peer-facing: authenticated by peer id + token in
                      # headers, which is a DIFFERENT credential from the
                      # operator's session. Open to the session gate and
                      # closed to anyone without a valid peer token.
                      "/api/v1/peer/accept", "/api/v1/peer/shelf",
                      "/api/v1/peer/saves",
                      "/api/v1/peer/netplay", "/api/v1/peer/netplay/invite")

        def _send_session(self, token: str, payload: dict):
            """Answer with a session cookie set (login and first-run setup)."""
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", _session_cookie(token, service.auth.session_seconds))
            raw = json.dumps(payload).encode()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)

        def _oidc_error(self, message: str, code: int = 400):
            """A login failure the person can read, with a way back.

            Not JSON: this arrives in a browser mid-redirect, and a bare 400
            body is a dead end. The reason is escaped — it can carry values
            echoed by the IdP.
            """
            from html import escape
            body = ("<!doctype html><meta charset='utf-8'><title>Sign-in "
                    "failed</title><body style='font:15px/1.5 system-ui;"
                    "max-width:34em;margin:4em auto;padding:0 1em'>"
                    "<h2>Sign-in did not complete</h2>"
                    f"<p>{escape(str(message))}</p>"
                    "<p><a href='/login'>Back to the sign-in page</a></p>")
            return self._send(code, body.encode("utf-8"),
                              "text/html; charset=utf-8")

        def _oidc_callback(self, query: dict):
            """Finish the OIDC round trip: verify, then issue a session.

            Every value the IdP returned is untrusted until checked. The
            state must match the cookie this browser got at /oidc/login, the
            PKCE verifier proves the code was issued to THIS client, and the
            nonce inside the id_token binds it to this login. oidc.authenticate
            raises OidcError — with a reason fit for the person waiting — on
            any failure; nothing here trusts anything it did not check.
            """
            from .oidc import (COOKIE_NONCE, COOKIE_STATE, COOKIE_VERIFIER,
                               OidcError)
            if service.oidc is None:
                return self._oidc_error("OIDC sign-in is not configured")
            # The IdP sends ?error=... when the person cancelled or it refused.
            error = (query.get("error") or [""])[0]
            if error:
                detail = (query.get("error_description") or [""])[0]
                return self._oidc_error(
                    f"The sign-in provider refused the request "
                    f"({error})" + (f": {detail}" if detail else ""))
            cookies = parse_cookies(self.headers.get("Cookie", ""))
            verifier = cookies.get(COOKIE_VERIFIER, "")
            expected_state = cookies.get(COOKIE_STATE, "")
            nonce = cookies.get(COOKIE_NONCE, "")
            if not verifier or not expected_state:
                return self._oidc_error(
                    "The sign-in session expired or the cookies were lost. "
                    "Start the sign-in again — a bookmarked callback URL will "
                    "not work.")
            code = (query.get("code") or [""])[0]
            state = (query.get("state") or [""])[0]
            if not code:
                return self._oidc_error("The provider returned no code")
            host = self.headers.get("X-Forwarded-Host") \
                or self.headers.get("Host") or ""
            proto = self.headers.get("X-Forwarded-Proto") or ""
            redirect_uri = service.oidc_redirect_uri(host, proto)
            try:
                identity = service.oidc.authenticate(
                    code, redirect_uri, verifier, state, expected_state, nonce)
            except OidcError as exc:
                log.warning("oidc login refused: %s", exc)
                return self._oidc_error(str(exc), code=403)
            except Exception as exc:              # noqa: BLE001
                log.warning("oidc login failed: %s: %s",
                            exc.__class__.__name__, exc)
                return self._oidc_error(
                    f"The sign-in could not be completed "
                    f"({exc.__class__.__name__})")
            # In. The session is the same signed cookie a password login gets;
            # who the person is rides inside it, so every later request knows
            # the account without asking the IdP again.
            #
            # Not a 303 to "/": the IdP started this navigation, so browsers
            # treat a redirect from here as cross-site and withhold the
            # SameSite=Strict cookie just set, and "/" serves the login page
            # again (#235). A page of our own that refreshes to "/" makes the
            # next request same-site, so the session cookie goes with it. The
            # Steam return (/api/v1/connect/steam/return) answers a page for
            # the same reason. A meta refresh needs no inline script.
            token = service.auth.issue_session(subject=identity.user)
            body = (b"<!doctype html><meta charset='utf-8'>"
                    b"<meta http-equiv='refresh' content='0;url=/'>"
                    b"<title>Signed in</title><a href='/'>Continue to ROMarr</a>")
            # Clear the flow cookies: they are single-use and a stale verifier
            # left in the jar would only ever confuse the next login.
            cleared = [("Set-Cookie", f"{name}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
                       for name in (COOKIE_VERIFIER, COOKIE_STATE, COOKIE_NONCE)]
            self._send(200, body, "text/html; charset=utf-8",
                       [("Cache-Control", "no-store"),
                        ("Set-Cookie", _session_cookie(token, service.auth.session_seconds)), *cleared])
            log.info("oidc sign-in: %s", identity.user)
            return None

        def _drain(self) -> None:
            """Read the request body before refusing it.

            A POST has already sent its body; replying without reading leaves
            those bytes in the socket and the client sees an aborted
            connection rather than the refusal. The refusal has to arrive to
            be useful.
            """
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
            except (ValueError, OSError):
                pass

        #: How much of an over-sized body is drained before the socket is
        #: simply closed. Generous, because draining costs one buffer rather
        #: than the whole body -- but not unbounded, or a caller declaring ten
        #: gigabytes holds a worker for as long as it cares to send them.
        DISCARD_CEILING = 16 << 20

        def _discard(self, length: int) -> None:
            """Throw a body away as it arrives, without ever holding it.

            `_drain` reads the body in one call, which is right for the small
            refusals it was written for and wrong for a body being refused
            precisely *because* it is enormous: `read(length)` allocates
            whatever the caller declared. This reads a chunk at a time and
            keeps none of it, so the memory cost is one buffer regardless.
            """
            remaining = min(max(length, 0), self.DISCARD_CEILING)
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except (ValueError, OSError):
                pass
            if length > self.DISCARD_CEILING:
                # More still coming than is worth waiting for. The reply is
                # already on its way; the connection goes rather than the
                # worker sitting through the rest.
                self.close_connection = True

        def _refuse_body(self, length: int) -> None:
            """Drop a body that is refused, waiting at most a few seconds for it.

            Reading what has arrived lets the sender see the refusal instead
            of a reset connection; a sender that declares a body and never
            sends it no longer holds the worker, and neither does one that
            sends it a byte at a time: the wait is one deadline for the whole
            body, and each read takes at most one receive. The connection
            then closes.
            """
            deadline = time.monotonic() + REFUSAL_DRAIN_SECONDS
            remaining = min(max(length, 0), self.DISCARD_CEILING)
            reader = getattr(self.rfile, "read1", self.rfile.read)
            try:
                while remaining > 0:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self.connection.settimeout(left)
                    chunk = reader(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except (AttributeError, ValueError, OSError):
                pass
            self.close_connection = True

        def _authorised(self) -> bool:
            # Single sign-on first, when configured. `self.client_address` is
            # the socket peer -- the only trustworthy source. Reading it from
            # X-Forwarded-For would let anybody claim to be the proxy, which
            # is the bypass the whole arrangement exists to close.
            if service.sso is not None:
                identity = service.sso.identify(
                    self.headers, peer=self.client_address[0])
                if identity.ok:
                    return True
                log.debug("sso refused: %s", identity.reason)
            cookies = parse_cookies(self.headers.get("Cookie", ""))
            query = parse_qs(urlparse(self.path).query)
            return service.auth.authorised(self.headers, query, cookies)

        def _gate(self, handler):
            """Refuse before doing anything, unless the path is open.

            Wrapped around every verb rather than checked inside each route:
            a route added later is protected by default, and forgetting to
            call a per-route check is exactly how the endpoints that queue
            downloads end up answering strangers.
            """
            path = urlparse(self.path).path
            # A dot-segment path can satisfy an open prefix such as /assets/
            # here and then be resolved to somewhere else entirely by the
            # library server it is relayed to (GHSA-rqvw-wx7h-5xq2). Nothing
            # legitimate needs one, so refuse it outright.
            if has_unsafe_path_segments(self.path):
                # Runs before rate limiting and auth, so never wait on a body:
                # answer and drop the connection instead of draining it.
                self.close_connection = True
                return self._json(400, {"error": "invalid path"})
            # Rate limit before authenticating, and key on the caller's
            # address: login is the one endpoint where guessing is the attack,
            # so it has to be limited for callers who have not authenticated
            # -- which is all of them, at that point.
            # Static portal assets, image relays, and library portal traffic are
            # exempt so cover grids and emulator cores never trip HTTP 429.
            if not (is_portal_asset(path)
                    or path.startswith(("/api/v1/asset", "/api/v1/portal/proxy"))
                    or is_portal_subpath(path)):
                category = RateLimiter.category_for(path)
                allowed, retry = service.limiter.check(
                    category, self.client_address[0])
                if not allowed:
                    # Drain first, for the same reason the 401 does: a POST has
                    # already sent its body, and replying without reading it
                    # aborts the connection so the caller never sees the 429 --
                    # which is precisely the caller who most needs to be told to
                    # slow down, and who will otherwise retry immediately.
                    self._drain()
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Retry-After", str(retry))
                    body = json.dumps({"error": "rate limited",
                                       "retry_after": retry}).encode()
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
            if (path in self.OPEN_PATHS
                    or path in ("/favicon.ico", "/favicon.svg", "/manifest.webmanifest",
                                "/service-worker.js", "/app-icon-192.png", "/app-icon-512.png")
                    or is_portal_asset(path)
                    or path.startswith("/netplay/invite/")
                    or path.startswith("/api/v1/netplay/public/")
                    or self._authorised()):
                return self._guard(handler)
            self._drain()
            return self._json(401, {
                "error": "unauthorised",
                "detail": "Send your key as the X-Api-Key header, as "
                          "Authorization: Bearer, or as ?apikey=. Find it "
                          "under Settings -> General, or set ROMARR_API_KEY.",
            })

        def do_GET(self):
            return self._gate(self._get)

        def do_POST(self):
            if urlparse(self.path).path == "/api/v1/mcp":
                from . import mcp
                # MCP always checks an explicit API header, even with REST auth disabled.
                return self._guard(lambda: mcp.http(self, service))
            return self._gate(self._post)

        def do_PUT(self):
            return self._gate(self._put)

        def do_DELETE(self):
            return self._gate(self._delete)

        def _get(self):
            """Serve UI HTML pages and JSON API GET endpoints."""
            route = urlparse(self.path)
            query = parse_qs(route.query)
            if route.path == "/api/v1/cloud/oauth/callback":
                from .cloud_routes import oauth_callback
                ok, message = oauth_callback(service, {k: v[0] for k, v in query.items()})
                if ok:
                    self.send_response(302)
                    self.send_header("Location", "/#cloud")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return self._json(400, {"error": message})
            if route.path == "/api/v1/cloud" or route.path.startswith("/api/v1/cloud/"):
                from .cloud_routes import get as cloud_get
                code, payload = cloud_get(service, route.path,
                                          {k: v[0] for k, v in query.items()})
                return self._json(code, payload)
            if route.path == "/api/v1/plugins/builtin":
                from .handheld_routes import builtin_catalogue
                return self._json(200, builtin_catalogue(service))
            if route.path.startswith("/api/v1/handheld/"):
                from .handheld_routes import get_route as handheld_get
                code, payload = handheld_get(service, route.path,
                                             {k: v[0] for k, v in query.items()})
                return self._json(code, payload)








            if route.path == "/api/v1/soundtracks/targets":
                return self._soundtrack_reply(lambda: service.soundtrack_targets((query.get("q") or [""])[0], (query.get("library") or [""])[0]))
            if route.path == "/api/v1/soundtracks/game":
                return self._soundtrack_reply(lambda: service.soundtrack_game(
                    (query.get("id") or [""])[0]))

            if route.path == "/api/v1/soundtracks/search":
                return self._soundtrack_reply(lambda: service.soundtrack_search(
                    (query.get("id") or [""])[0], (query.get("q") or [""])[0]))

            if route.path == "/api/v1/soundtracks/torrents":
                return self._soundtrack_reply(lambda: service.soundtrack_torrents(
                    (query.get("id") or [""])[0], (query.get("q") or [""])[0]))

            if route.path == "/api/v1/soundtracks/dups":
                return self._soundtrack_reply(lambda: service.soundtrack_dups((query.get("library") or [""])[0]))

            if route.path == "/api/v1/soundtracks/library/search":
                return self._soundtrack_reply(lambda: service.soundtrack_library_search(
                    (query.get("q") or [""])[0]))

            if route.path == "/api/v1/soundtracks/library/browse":
                return self._soundtrack_reply(lambda: service.soundtrack_library_browse(
                    (query.get("path") or [""])[0]))

            if route.path == "/api/v1/soundtracks/jobs":
                return self._json(200, service.soundtrack_jobs())

            if route.path in ("/favicon.ico", "/favicon.svg"):
                return self._send(200, ui_favicon_svg().encode("utf-8"),
                                  "image/svg+xml")
            if route.path == "/manifest.webmanifest":
                return self._send(200, web_manifest().encode(), "application/manifest+json")
            if route.path == "/service-worker.js":
                return self._send(200, service_worker().encode(), "application/javascript")
            if route.path in ("/app-icon-192.png", "/app-icon-512.png"):
                size = 192 if route.path == "/app-icon-192.png" else 512
                return self._send(200, app_icon(size), "image/png")
            if route.path == "/link":
                # Served before the sign-in check on purpose, and without
                # consulting anything: the visitor is a stranger holding a
                # link, and the page's whole job is to tell them what they
                # are holding and get them onto their OWN server with it.
                return self._send(200, ui_link_page().encode("utf-8"),
                                  "text/html; charset=utf-8")
            if route.path in ("/", "/login"):
                # The app shell only for somebody who is already in. Serving
                # it to everybody is what made issue #8 so confusing: the UI
                # rendered, looked healthy, and then every request it made
                # came back 401 with nowhere to go and fix it.
                if service.auth.enabled and not self._authorised():
                    return self._send(
                        200,
                        ui_login_page(claimed=service.claimed,
                                      totp=service.auth.totp.enabled,
                                      oidc=service.oidc_status())
                        .encode("utf-8"),
                        "text/html; charset=utf-8")
                if route.path == "/login":
                    if (self.headers.get("Sec-Fetch-Dest") == "iframe"
                            or "portal" in self.headers.get("Referer", "")
                            or "proxy" in self.headers.get("Referer", "")):
                        return self._serve_portal_proxy(
                            target="", sub_path="/", method="GET")
                    # Already signed in; nothing to log into.
                    self.send_response(303)
                    self.send_header("Location", "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return self._send(200, ui_page().encode("utf-8"),
                                  "text/html; charset=utf-8")

            # --- *arr-shaped API ---------------------------------------
            if route.path == "/api/v1/game":
                # Served from the background cache. Calling RomM here meant the
                # page waited behind whatever else was querying that table.
                return self._json(200, service.library_view(
                    platform=(query.get("platform") or [""])[0],
                    q=(query.get("q") or [""])[0],
                    offset=int((query.get("offset") or ["0"])[0] or 0),
                    limit=int((query.get("limit") or ["120"])[0] or 120),
                    genre=(query.get("genre") or [""])[0],
                    region=(query.get("region") or [""])[0],
                    decade=(query.get("decade") or [""])[0],
                    origin=(query.get("origin") or [""])[0],
                    source=(query.get("source") or [""])[0],
                    sort=(query.get("sort") or [""])[0]))
            if route.path == "/api/v1/wanted/missing":
                return self._json(200, {"items": service.store.missing()})
            if route.path == "/api/v1/queue/import-plan":
                return self._json(200, service.queue_import_plan(int((query.get("index") or ["-1"])[0]), {}))
            if route.path == "/api/v1/lookup":
                term = (query.get("q") or [""])[0].strip()
                if not term or len(term) > 200:
                    return self._json(400, {"error": "q is required"})
                return self._json(200, service.lookup(term, (query.get("platform") or [""])[0]))
            if route.path == "/api/v1/game/trending-mods":
                return self._json(200, service.trending_mods((query.get("title") or [""])[0]))
            if route.path == "/api/v1/game/time-to-beat":
                return self._json(200, service.time_to_beat((query.get("title") or [""])[0]))
            if route.path == "/api/v1/lancache/prefill":
                return self._json(200, service.lancache_prefill_status())
            if route.path == "/api/v1/lancache/check":
                return self._json(200, service.lancache_check())
            if route.path == "/api/v1/i18n":
                return self._json(200, i18n.payload(
                    (query.get("lang") or [""])[0],
                    service.store.settings.get(i18n.SETTING_KEY, ""),
                    self.headers.get("Accept-Language", "")))
            if route.path == "/api/v1/game/detail":
                return self._json(200, service.game_detail(
                    (query.get("platform") or [""])[0],
                    (query.get("id") or [""])[0],
                    (query.get("title") or [""])[0],
                    (query.get("source") or [""])[0],
                    (query.get("library_id") or [""])[0]))
            if route.path == "/api/v1/queue":
                return self._json(200, {
                    "items": service.queue_rows(),
                    "max_queue": service.store.queue_limit,
                })
            if route.path == "/api/v1/history":
                limit = int((query.get("limit") or ["100"])[0])
                return self._json(200, {"items": service.store.history(limit)})
            if route.path == "/api/v1/log":
                limit = int((query.get("limit") or ["200"])[0])
                return self._json(200, {"items": service.store.history(limit)})
            if route.path == "/api/v1/log/tail":
                return self._json(200, service.logring.tail(
                    since=int((query.get("since") or ["0"])[0] or 0),
                    level=(query.get("level") or [""])[0],
                    limit=int((query.get("limit") or ["200"])[0])))
            if route.path == "/api/v1/discover/library":
                return self._json(200, service.discover_library(
                    shelf=(query.get("shelf") or ["top-rated"])[0],
                    genre=(query.get("genre") or [""])[0],
                    value=(query.get("value") or [""])[0],
                    limit=int((query.get("limit") or ["40"])[0] or 40)))
            if route.path == "/api/v1/calendar/library":
                return self._json(200, service.library_calendar(
                    decade=(query.get("decade") or [""])[0],
                    view=(query.get("view") or ["releases"])[0],
                    month=(query.get("month") or [""])[0],
                    day=(query.get("day") or [""])[0],
                    limit=int((query.get("limit") or ["200"])[0] or 200)))
            if route.path == "/api/v1/discover/platform":
                def _int(name: str, default: int) -> int:
                    try:
                        return int((query.get(name) or [str(default)])[0] or default)
                    except ValueError:
                        return default
                return self._json(200, service.discover_platform(
                    (query.get("platform") or [""])[0],
                    sort=(query.get("sort") or ["popular"])[0] or "popular",
                    query=(query.get("q") or [""])[0],
                    page=_int("page", 1), limit=_int("limit", 40),
                    provider=(query.get("provider") or [""])[0]))
            if route.path == "/api/v1/themes":
                return self._json(200, ui_themes.listing(service.store.settings))
            if route.path == "/api/v1/discover/saved":
                return self._json(200, {"items": discover_saved.listing(service.store.settings),
                                        "max": discover_saved.MAX_SAVED})
            if route.path == "/api/v1/discover/scene":
                try:
                    limit = int((query.get("limit") or ["60"])[0] or 60)
                except ValueError:
                    limit = 60
                return self._json(200, service.discover_scene(
                    limit=limit, refresh=(query.get("refresh") or [""])[0] == "1"))
            if route.path == "/api/v1/discover":
                return self._json(200, metadata_discover(
                    service.store.list_items("metadata_providers"),
                    shelf=(query.get("shelf") or ["popular"])[0],
                    limit=int((query.get("limit") or ["40"])[0])))
            if route.path == "/api/v1/indexer":
                # Configured entries first, then whatever Prowlarr proxies --
                # the latter are managed there and shown read-only, the way an
                # *arr shows an indexer it did not define.
                # redact_indexer, not the downloaders redact: its secret set
                # covers passkey (torrentrss), which downloaders does not
                # declare and would have shipped to the browser in the clear.
                items = [redact_indexer(i)
                         for i in service.store.list_items("indexers")]
                proxied, err = [], None
                prowlarr_cfg = getattr(service.prowlarr, "_config", None)
                if str(getattr(prowlarr_cfg, "base_url", "") or "").strip():
                    try:
                        proxied = service.prowlarr.indexers()
                    except Exception as exc:
                        # A sentence, not a Python exception: the card shows it.
                        log.warning("prowlarr indexer list failed: %s", exc)
                        err = ("Prowlarr did not answer. Check its address and API key "
                               "under Indexers.")
                return self._json(200, {"items": items, "proxied": proxied,
                                        "error": err})
            if route.path == "/api/v1/hydra/library":
                from .hydra import library_sources

                try:
                    rows = library_sources(query=(query.get("q") or [""])[0][:100])
                except Exception as err:
                    return self._json(502, {"items": [], "error":
                                            f"library.hydra.wiki did not answer "
                                            f"({type(err).__name__})"})
                return self._json(200, {"items": rows})
            if route.path == "/api/v1/downloadclient":
                return self._json(200, {"items": service.download_clients()})
            if route.path == "/api/v1/downloadclient/schema":
                return self._json(200, {"types": CLIENT_TYPES})
            if route.path == "/api/v1/downloadclient/browser":
                return self._json(200, service.browser_capability())
            if route.path == "/api/v1/emulators":
                try:
                    result = EmulatorHub(service.store.path.parent).catalog(
                        (query.get("q") or [""])[0], int((query.get("offset") or ["0"])[0]),
                        int((query.get("limit") or ["60"])[0]),
                        host_platform=(query.get("host_platform") or [""])[0],
                        system_family=(query.get("system_family") or [""])[0])
                    return self._json(200, result)
                except (ValueError, OSError):
                    return self._json(400, {"error": "Could not load this catalog page"})
            if route.path == "/api/v1/emulators/resources":
                try:
                    return self._json(200, resource_catalog(
                        (query.get("q") or [""])[0], int((query.get("offset") or ["0"])[0]),
                        int((query.get("limit") or ["60"])[0])))
                except (ValueError, OSError):
                    return self._json(400, {"error": "Could not load this resource page"})
            if route.path == "/api/v1/emulators/forks":
                try:
                    result = EmulatorHub(service.store.path.parent).inventory.forks(
                        (query.get("id") or [""])[0], int((query.get("page") or ["1"])[0]))
                    return self._json(200, result)
                except (ValueError, OSError, requests.RequestException):
                    return self._json(400, {"error": "Could not load this fork page. Open the source repository to browse forks."})
            if route.path in ("/api/v1/emulators/cores", "/api/v1/emulators/cores/readiness"):
                try:
                    core_hub = CoreHub(service.store.path.parent)
                    if route.path.endswith("/readiness"):
                        result = core_hub.readiness((query.get("id") or [""])[0])
                    else:
                        result = core_hub.catalog((query.get("q") or [""])[0],
                            int((query.get("offset") or ["0"])[0]), int((query.get("limit") or ["60"])[0]))
                    return self._json(200, result)
                except (ValueError, OSError):
                    return self._json(400, {"error": "Could not load this core"})
            if route.path == "/api/v1/emulators/release":
                try:
                    result = EmulatorHub(service.store.path.parent).release(
                        (query.get("id") or [""])[0])
                    return self._json(200, result)
                except (ValueError, requests.RequestException):
                    return self._json(400, {"error": "Could not check this upstream release. Use its downloads page."})
            if route.path == "/api/v1/systems/readiness":
                try:
                    from . import runtime_setup as _rs
                    mgr = service.runtime_manager()
                    plat = (query.get("platform") or [""])[0].strip()
                    result = mgr.system_readiness(plat) if plat else mgr.list_systems()
                    return self._json(200, result)
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
                except OSError:
                    return self._json(500, {"error": "Could not inspect system readiness"})
            if route.path == "/api/v1/storefronts":
                try:
                    from .storefronts import StorefrontManager
                    return self._json(200, StorefrontManager(service.store.path.parent).overview())
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/games":
                try:
                    from .storefronts import StorefrontManager
                    store_id = (query.get("store") or [""])[0].strip() or None
                    return self._json(200, StorefrontManager(service.store.path.parent).list_games(store_id))
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/auth-url":
                try:
                    from .storefronts import StorefrontManager
                    store_id = (query.get("store") or [""])[0].strip()
                    return self._json(200, StorefrontManager(service.store.path.parent).auth_url(store_id))
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/agent/capabilities":
                try:
                    from .local_agent import LocalAgent
                    return self._json(200, LocalAgent(service.store.path.parent).capabilities())
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/backends/wine/status":
                try:
                    from .backends import WineProtonRunner
                    runner = WineProtonRunner(service.store.path.parent)
                    return self._json(200, {**runner.status(), "prefixes": runner.list_prefixes()})
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/cartridge/status":
                try:
                    return self._json(200, CartridgeHub(service.store.path.parent).status())
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/downloadclient/mdm":
                return self._json(200, service.mdm_capability())
            if route.path == "/metrics":
                # Authenticated like everything else. A metrics endpoint that
                # is open while the rest of the app is not is a hole with a
                # Grafana dashboard attached: it names every dependency, the
                # queue depth and the library size.
                return self._send(200, service.metrics().encode(),
                                  "text/plain; version=0.0.4; charset=utf-8")
            if route.path == "/api/v1/backup":
                include = query.get("secrets", ["0"])[0] in ("1", "true", "yes")
                return self._json(200, make_backup(service.store.settings,
                                                   include_secrets=include))
            if route.path == "/api/v1/export":
                what = (query.get("what", ["library"])[0] or "library").lower()
                rows = {
                    "library": service.library_view().get("items", []),
                    "wanted": service.store.missing(),
                    "blocklist": service.store.list_items("blocklist"),
                }.get(what)
                if rows is None:
                    return self._json(400, {"error": "unknown export"})
                if query.get("format", ["json"])[0].lower() == "csv":
                    return self._send(200, to_csv(rows).encode(),
                                      "text/csv; charset=utf-8")
                return self._json(200, {"items": rows})
            if route.path == "/api/v1/hub/catalogue":
                catalogue = hub.plugins()
                items = catalogue.get("items") or []
                found = hub_search(
                    items,
                    query.get("q", [""])[0],
                    capability=query.get("capability", [""])[0],
                    platform=query.get("platform", [""])[0],
                    installed={"1": True, "0": False}.get(
                        query.get("installed", [""])[0]),
                )
                return self._json(200, {
                    "items": found,
                    "facets": hub_facets(items),
                    "total": len(items),
                    "matched": len(found),
                    "sources": catalogue.get("sources") or {},
                    "runtime": catalogue.get("runtime", True),
                    "notice": catalogue.get("notice") or "",
                    "error": catalogue.get("error"),
                })
            if route.path == "/api/v1/calendar":
                return self._json(200, metadata_calendar(
                    service.store.list_items("metadata_providers"),
                    days_back=int(query.get("back", ["30"])[0] or 30),
                    days_ahead=int(query.get("ahead", ["60"])[0] or 60)))
            if route.path == "/api/v1/blocklist":
                return self._json(200, {"items": service.blocklist.as_items()})
            if route.path == "/api/v1/connection":
                secrets = {"url", "urls", "token", "password", "key", "secret"}
                items = []
                for cfg in service.store.list_items("connections"):
                    items.append({k: ("********" if k in secrets and v else v)
                                  for k, v in cfg.items()})
                return self._json(200, {"items": items})
            if route.path == "/api/v1/connection/schema":
                # Both shapes: the provider cards read the flat list, and
                # the generic editor reads per-type field definitions. A
                # webhook URL IS the credential for most of these, so it is
                # a secret field.
                types = {}
                for name, spec in NOTIFIERS.items():
                    types[name] = {
                        "label": spec["label"], "protocol": "notification",
                        "fields": [
                            {"name": "name", "label": "Name", "type": "text",
                             "default": spec["label"]},
                            {"name": "enable", "label": "Enable",
                             "type": "bool", "default": True},
                        ] + [
                            {"name": f, "label": FIELD_LABELS.get(f, f.replace("_", " ").title()),
                             "type": ("secret" if f in ("url", "token",
                                                        "password", "key", "secret")
                                      else "text"),
                             "default": "",
                             "help": (spec["help"] if f == "url" else
                                      FIELD_HELP.get(f, ""))}
                            for f in spec["fields"]
                        ] + [
                            {"name": "events", "label": "Events", "type": "list",
                             "help": "grab, import, upgrade, failure, "
                                     "bad-dump, update. Empty means all."},
                        ],
                    }
                return self._json(200, {"types": types, "list": [
                    {"name": name, "label": spec["label"],
                     "fields": list(spec["fields"]), "help": spec["help"]}
                    for name, spec in NOTIFIERS.items()]})
            if route.path == "/api/v1/tag":
                return self._json(200, {
                    "tags": service.store.settings.get("_tags") or {}})
            if route.path in ("/api/v1/update/prs", "/api/v1/update/releases"):
                try:
                    if route.path.endswith("/prs"):
                        page = (query.get("page") or ["1"])[0]
                        if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
                            raise ValueError("Choose a valid pull request page.")
                        return self._json(200, release_controls.list_prs(int(page)))
                    channel = (query.get("channel") or ["stable"])[0]
                    return self._json(200, release_controls.browse_releases(channel))
                except (ValueError, requests.RequestException) as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/update/pr-preview/check":
                build = get_build_info(VERSION)
                ref = re.fullmatch(r"refs/pull/([1-9][0-9]{0,8})/(head|merge)", build.get("source_ref", ""))
                repository = build.get("source_repository", "")
                revision = build.get("source_revision", "")
                if (build.get("type") != "development" or not ref
                        or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository)
                        or not re.fullmatch(r"[0-9a-f]{40}", revision)):
                    return self._json(409, {"error": "Update status is unavailable."})
                # Leave room for the server reply inside the browser's 12-second timeout.
                started_ns = time.monotonic_ns()
                deadline = time.monotonic() + 10
                try:
                    pull_state, latest = release_controls.preview_revision(
                        repository, int(ref[1]), ref[2], deadline=deadline)
                except (release_controls.GitHubMetadataError, release_controls.GitHubMetadataBusy) as exc:
                    return self._json(502, {"error": str(exc)})
                except ValueError:
                    return self._json(502, {"error": "Couldn’t check for updates."})
                if pull_state == "closed":
                    state, message = "unavailable", "This pull request is closed."
                elif pull_state == "pending":
                    state, message = "unavailable", "GitHub is still preparing the merge build. Try again shortly."
                elif latest is None:
                    state, message = "unavailable", "GitHub doesn’t have a verified merge build for this PR."
                elif latest == revision:
                    state, message = "current", "You’re up to date."
                else:
                    state, message = "available", "Different PR build on GitHub."
                result = {"state": state, "message": message}
                if state == "available":
                    result["latest_revision"] = latest
                    latest_at = release_controls.preview_commit_time(repository, latest, deadline=deadline)
                    result["latest_at"] = latest_at
                    result["latest_date"] = latest_at[:10]
                if state in ("current", "available"):
                    result["installed_at"] = (
                        build.get("source_committed_at") or
                        (result.get("latest_at") if revision == latest else None) or
                        release_controls.preview_commit_time(repository, revision, deadline=deadline)
                    )
                try:
                    result = service.record_preview_check(build, result, started_ns=started_ns)
                except OSError:
                    return self._json(503, {"error": "Couldn’t save the preview check."})
                return self._json(200, result)
            if route.path == "/api/v1/update":
                return self._json(200, service.update_status())
            if route.path == "/api/v1/asset":
                # The mixed-content relay for library images (issue #49).
                # Auth is the session gate every route here already passed --
                # an <img> tag carries the cookie. The origin check inside
                # fetch_asset is what keeps this from being an open proxy.
                target = (query.get("url") or [""])[0]
                code, ctype, body = service.fetch_asset(target)
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                if code == 200:
                    # Covers repeat on every shelf render; a day of browser
                    # cache is the difference between a poster grid that
                    # loads and one that hammers the library server.
                    self.send_header("Cache-Control",
                                     "private, max-age=86400")
                self.end_headers()
                return self.wfile.write(body)
            if route.path == "/api/v1/portal/proxy":
                return self._serve_portal_proxy(
                    target=(query.get("url") or [""])[0],
                    sub_path=(query.get("path") or [""])[0],
                    method="GET",
                )
            if route.path == "/api/v1/manualimport":
                try:
                    offset = int(query.get("offset", ["0"])[0])
                    limit = int(query.get("limit", ["2000"])[0])
                except ValueError:
                    offset, limit = -1, 0
                if offset < 0 or not 1 <= limit <= 2000:
                    return self._json(400, {"error": "offset must be nonnegative and limit must be 1–2000"})
                return self._json(200, service.scan(
                    query.get("path", [""])[0], offset=offset, limit=limit))
            if route.path == "/api/v1/collection/plan":
                return self._json(200, service.collection_plan(
                    query.get("dat", [""])[0],
                    query.get("platform", [""])[0],
                    one_game_one_rom=query.get("onegame", ["1"])[0] != "0",
                    regions=[r for r in query.get("regions", [""])[0].split(",")
                             if r] or None,
                    translation_policy=query.get("translation_policy",
                                                 [""])[0] or None,
                    translation_langs=[
                        c for c in query.get("translation_langs", [""])[0]
                        .split(",") if c] or None,
                    preferred_languages=(
                        [c for c in query.get("preferred_languages", [""])[0]
                         .split(",") if c.strip()]
                        if ("preferred_languages" in query
                            or "preferred_languages=" in (route.query or ""))
                        else None),
                    region_mode=query.get("region_mode", [""])[0] or None,
                    exclude=(
                        [e for e in query.get("exclude", [""])[0].split(",")
                         if e]
                        if ("exclude" in query
                            or "exclude=" in (route.query or ""))
                        else None)))
            if route.path == "/api/v1/collection":
                return self._json(200, service.collection_status())
            if route.path == "/api/v1/collection/source":
                query = parse_qs(route.query or "")
                include_all = (query.get("all") or [""])[0].lower() in ("1", "true", "yes")
                return self._json(200, service.collection_source_torrents(include_all))
            if route.path == "/api/v1/openapi.json":
                return self._json(200, openapi_spec(VERSION))
            if route.path == "/api/v1/metadataprovider":
                from .metadata import PROVIDERS as _MP
                secrets = set(METADATA_SECRET_FIELDS)
                with service._metadata_lock:
                    providers = service.store.list_items("metadata_providers")
                    revision = service.metadata_revision
                items = []
                for cfg in providers:
                    items.append({k: ("********" if k in secrets and v else v)
                                  for k, v in cfg.items()})
                return self._json(200, {"items": items,
                                        "revision": revision})
            if route.path == "/api/v1/metadataprovider/schema":
                # The generic editor's shape: per-type field definitions,
                # secrets marked so they render as password inputs and are
                # kept on edit.
                from .metadata import PROVIDERS as _MP
                types = {}
                for name, spec in _MP.items():
                    types[name] = {
                        "label": spec["label"],
                        "protocol": "metadata",
                        "fields": [
                            {"name": "name", "label": "Name", "type": "text",
                             "default": spec["label"]},
                            {"name": "enable", "label": "Enable",
                             "type": "bool", "default": True},
                        ] + [
                            # `labels` where the storage key and the thing
                            # the operator is holding have drifted apart:
                            # IGDB's `token` is a Twitch client secret, and
                            # a box labelled "Token" next to help text about
                            # a secret is how somebody pastes the wrong half
                            # of the credential.
                            {"name": f,
                             "label": spec.get("labels", {}).get(
                                 f, f.replace("_", " ").title()),
                             "type": "secret", "default": "",
                             "help": spec.get("help", "")}
                            for f in spec["fields"]
                        ],
                    }
                return self._json(200, {"types": types})
            if route.path == "/api/v1/metadata/schema":
                return self._json(200, {"providers": [
                    {"name": name, "label": spec["label"],
                     "fields": list(spec["fields"]), "help": spec["help"]}
                    for name, spec in METADATA_PROVIDERS.items()]})
            if route.path == "/api/v1/metadata/lookup":
                # A caller holding a verified dump's hashes (and its DAT name)
                # passes them, and hash-aware providers such as ScreenScraper
                # look the file up by hash instead of by name.
                hashes = {}
                for name, size in (("crc", 8), ("md5", 32), ("sha1", 40)):
                    value = (query.get(name, [""])[0] or "").strip().lower()
                    if value:
                        if not re.fullmatch(r"[0-9a-f]{%d}" % size, value):
                            return self._json(400, {"error": f"{name} must be {size} hex characters"})
                        hashes[name] = value
                filename = query.get("filename", [""])[0]
                verification = None
                if hashes:
                    from types import SimpleNamespace
                    verification = SimpleNamespace(
                        status="verified", game=query.get("dat_name", [""])[0][:300],
                        rom=SimpleNamespace(name=filename, **{k: hashes.get(k, "") for k in ("crc", "md5", "sha1")}))
                return self._json(200, service.identify(
                    filename=filename, verification=verification,
                    platform=query.get("platform", [""])[0][:64]))
            if route.path == "/api/v1/frontend/formats":
                return self._json(200, {"formats": [
                    {"name": name, "label": spec["label"],
                     "filename": spec["filename"]}
                    for name, spec in FRONTEND_FORMATS.items()]})
            if route.path == "/api/v1/frontend/export":
                name = (query.get("format", ["launchbox"])[0] or "").lower()
                spec = FRONTEND_FORMATS.get(name)
                if spec is None:
                    return self._json(400, {
                        "error": "unknown format",
                        "known": sorted(FRONTEND_FORMATS)})
                from .frontends import mapped_rows
                rows = service.frontend_rows(query.get("platform", [""])[0])
                try:
                    rows = mapped_rows(rows, query.get("path_from", [""])[0],
                                       query.get("path_to", [""])[0])
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
                return self._send(200, spec["render"](rows).encode("utf-8"),
                                  spec["content_type"])
            if route.path == "/api/v1/indexer/schema":
                return self._json(200, {"types": INDEXER_TYPES})
            if route.path == "/api/v1/library":
                return self._json(200, {"items": service.libraries_status()})
            if route.path == "/api/v1/library/config":
                return self._json(200, {
                    "items": [redact_library(lib) for lib in service.store.list_items("libraries")],
                    "ggrequestz_url": service.ggrequestz_url,
                    "library_path": str(service.library),
                })
            if route.path == "/api/v1/library/schema":
                return self._json(200, {"types": LIBRARY_TYPES})
            if route.path == "/api/v1/library/scrape/status":
                return self._json(200, service.scrape_library_status())
            if route.path == "/api/v1/backlog":
                try:
                    data = service.backlog_store().list_entries(
                        status=(query.get("status") or [""])[0],
                        platform=(query.get("platform") or [""])[0],
                        q=(query.get("q") or [""])[0],
                        limit=int((query.get("limit") or ["500"])[0] or 500),
                    )
                    return self._json(200, data)
                except ValueError as err:
                    return self._json(400, {"ok": False, "error": str(err)})
            if route.path == "/api/v1/backlog/journal":
                journal = service.play_journal()
                try:
                    key = journal.key((query.get("game_key") or [""])[0],
                                      title=(query.get("title") or [""])[0],
                                      platform=(query.get("platform") or [""])[0])
                except ValueError as err:
                    return self._json(400, {"ok": False, "error": str(err)})
                return self._json(200, {"game_key": key, "entries": journal.entries(key),
                                        "screenshots": journal.screenshots(key)})
            if route.path == "/api/v1/backlog/screenshot":
                try:
                    found = service.play_journal().screenshot_file((query.get("id") or [""])[0])
                except ValueError:
                    found = None
                if found is None:
                    return self._json(404, {"error": "no such screenshot"})
                data, ctype = found
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
                self.send_header("Cache-Control", "private, max-age=86400")
                self.end_headers()
                return self.wfile.write(data)
            if route.path == "/api/v1/backlog/roulette":
                try:
                    cached = getattr(service, "_library_cache", None)
                    shelf_games = (cached[0] if cached and cached[0] else [])
                    shelf_rows = []
                    for g in shelf_games:
                        shelf_rows.append({
                            "id": getattr(g, "id", ""),
                            "name": getattr(g, "name", ""),
                            "platform": getattr(g, "platform", ""),
                            "cover": getattr(g, "cover", ""),
                            "year": getattr(g, "year", 0),
                            "genres": getattr(g, "genres", ()),
                        })
                    res = service.backlog_store().spin_roulette(
                        shelf_rows,
                        platform=(query.get("platform") or [""])[0],
                        genre=(query.get("genre") or [""])[0],
                        status=(query.get("status") or [""])[0],
                    )
                    return self._json(200, res)
                except ValueError as err:
                    return self._json(400, {"ok": False, "error": str(err)})
            if route.path == "/api/v1/pc-intel":
                return self._json(200, pc_intel_links(
                    (query.get("title") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    steam_appid=(query.get("steam_appid") or [""])[0],
                ))
            if route.path == "/api/v1/upgrades/revisions":
                shelf_rows = [
                    {
                        "id": getattr(g, "id", ""),
                        "name": getattr(g, "name", ""),
                        "file_name": getattr(g, "file_name", ""),
                        "platform": getattr(g, "platform", ""),
                    }
                    for g in ((getattr(service, "_library_cache", None) or (None,))[0] or [])
                ]
                return self._json(200, scan_upgrade_candidates(shelf_rows))
            if route.path == "/api/v1/upgrades/compare":
                cur = (query.get("current") or [""])[0]
                cand = (query.get("candidate") or [""])[0]
                if not cur or not cand:
                    return self._json(400, {"ok": False, "error": "current and candidate query params are required"})
                return self._json(200, compare_upgrade(cur, cand))
            if route.path == "/api/v1/doctor/scan":
                return self._json(200, scan_library_health(Path(service.library)))
            if route.path == "/api/v1/switch/updates":
                return self._json(200, service.switch_updates((query.get("refresh") or [""])[0] == "1"))
            if route.path == "/api/v1/switch/gaps":
                return self._json(200, service.switch_updates(cached_only=True))
            if route.path == "/api/v1/switch/nsz":
                return self._json(200, service.switch_nsz_status())
            if route.path == "/api/v1/file-reports":
                return self._json(200, service.report_manager().list())
            if route.path == "/api/v1/setup/status":
                return self._json(200, service.setup_status())
            if route.path == "/api/v1/config":
                return self._json(200, service.safe_settings())
            if route.path == "/api/v1/system/status":
                return self._json(200, service.status())
            if route.path == "/api/v1/system/counts":
                return self._json(200, service.counts())
            if route.path == "/api/v1/system/apikey":
                # Deliberately its own authenticated route rather than part
                # of safe_settings, which exists to strip credentials.
                return self._json(200, {"api_key": service.auth.api_key})
            if route.path == "/api/v1/system/tasks":
                return self._json(200, {"items": service.scheduler.status()})
            if route.path == "/api/v1/health/report":
                return self._json(200, health.build_report(service))
            if route.path == "/api/v1/health/support-bundle":
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                return self._send(
                    200, support_bundle.build_bundle(service), "application/zip",
                    (("Content-Disposition",
                      f'attachment; filename="romarr-support-{stamp}.zip"'),
                     ("Cache-Control", "no-store")))
            if route.path == "/api/v1/capture/status":
                # What the extension's options page calls to prove its
                # settings work. Authenticated, so a wrong key answers 401 --
                # which is the entire value of the test. Pointing it at
                # /api/health instead would have reported success for a key
                # the server had rejected, because health answers strangers.
                return self._json(200, capture_status(
                    capture_index_dir(service._env, service.store.path)))
            if route.path == "/api/v1/extension/downloads":
                from .extension_downloads import ExtensionDownloadManager
                with service._lock:
                    mgr = getattr(service, "_ext_dl_mgr", None)
                    if mgr is None:
                        mgr = ExtensionDownloadManager()
                        service._ext_dl_mgr = mgr
                return self._json(200, mgr.get_status(
                    query.get("job_id", [""])[0]))
            if route.path == "/api/v1/peer/saves":
                # Peer-facing save sync: list this ROMarr's saves, or send one.
                # Only for a linked ROMarr the operator allowed to keep saves here.
                peer = service.federation.authenticate(
                    self.headers.get("X-Peer-Id", ""),
                    self.headers.get("X-Peer-Token", ""))
                if peer is None:
                    return self._json(401, {"error": "unknown peer"})
                if not peer.share_saves:
                    return self._json(403, {"error": "save sync is not allowed for you here"})
                from . import save_sync
                folders = service.save_folders()
                if (query.get("download") or [""])[0] == "1":
                    try:
                        data = folders.read(str((query.get("path") or [""])[0]))
                    except (ValueError, OSError):
                        return self._json(404, {"error": "no such save"})
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("X-Save-Sha256", save_sync.sha256_bytes(data))
                    self.end_headers()
                    return self.wfile.write(data)
                return self._json(200, {"version": 1, "origin": service.federation.name,
                                        "items": save_sync.serve_list(folders)})
            if route.path == "/api/v1/saves":
                return self._json(200, service.save_sync_status())
            if route.path == "/api/v1/peer/shelf":
                # Peer-facing. Authenticated by peer id + token, never by
                # the operator's session -- a peer is not a user here.
                peer = service.federation.authenticate(
                    self.headers.get("X-Peer-Id", ""),
                    self.headers.get("X-Peer-Token", ""))
                if peer is None:
                    return self._json(401, {"error": "unknown peer"})
                arg = lambda name: (query.get(name) or [""])[0]  # noqa: E731
                if arg("stats") == "1":
                    # The leaderboard (#585): a few counts, only when this
                    # server has chosen to share them with friends.
                    card, why = service.peer_stats(peer)
                    if why:
                        return self._json(403, {"error": why})
                    return self._json(200, {"stats": card, "origin": service.federation.name})
                if arg("emulators") == "1":
                    rows, why = service.peer_emulators(peer)
                    if why:
                        return self._json(403, {"error": why})
                    return self._json(200, {"items": rows, "origin": service.federation.name})
                wants_file = arg("download") == "1" or arg("checksum") == "1"
                if arg("manifest") == "1" or (wants_file and (arg("file") or arg("emulator") or arg("bios"))):
                    # The whole-game protocol: a manifest names every file of
                    # one game (or one emulator package), and each file is
                    # then fetched and checked by naming a member of that
                    # manifest -- never by a path the caller chose.
                    if arg("emulator"):
                        folder, members, err = service.peer_emulator_set(peer, arg("emulator"))
                        plat_slug = ""
                    elif arg("bios"):
                        folder, members, err = service.peer_bios_set(peer, arg("bios"), arg("platform"))
                        plat_slug = ""
                    else:
                        folder, members, plat_slug, err = service.peer_resolve_set(
                            peer, arg("title"), arg("platform"), arg("sha1"))
                    if err:
                        code = 403 if ("not enabled" in err or "has not shared" in err) else 404
                        return self._json(code, {"error": err})
                    if arg("manifest") == "1":
                        files = []
                        for rel, fpath in members:
                            info = fpath.stat()
                            files.append({"path": rel, "size": info.st_size})
                        return self._json(200, {"version": 1, "folder": folder,
                                                "platform": plat_slug, "files": files,
                                                "bytes": sum(f["size"] for f in files)})
                    member = next((fp for rel, fp in members if rel == arg("file")), None)
                    if member is None:
                        return self._json(404, {"error": "that file is not part of this game"})
                    if arg("checksum") == "1":
                        return self._json(200, {"path": arg("file"),
                                                "size": member.stat().st_size,
                                                "sha256": service.peer_hashes().sha256(member)})
                    return self._send_peer_file(member, plat_slug)
                if arg("download") == "1":
                    fpath, plat_slug, err = service.peer_resolve_file(
                        peer, arg("title"), arg("platform"), arg("sha1"))
                    if fpath is None:
                        code = 403 if "not enabled" in err else 404
                        return self._json(code, {"error": err})
                    if fpath.is_dir():
                        return self._json(409, {"error": "this game is a folder of files; "
                                                         "update ROMarr on your side to copy it"})
                    return self._send_peer_file(fpath, plat_slug)
                try:
                    offset = max(0, int((query.get("offset") or ["0"])[0] or 0))
                    limit = max(1, min(int((query.get("limit") or [str(SHELF_PAGE)])[0]
                                           or SHELF_PAGE), SHELF_PAGE))
                except ValueError:
                    return self._json(400, {"error": "offset and limit must be whole numbers"})
                items, total = service.peer_shelf(peer, offset=offset, limit=limit)
                return self._json(200, {"items": items,
                                        "total": total, "offset": offset,
                                        "origin": service.federation.name,
                                        "access": peer.access,
                                        "scope": peer.scope})
            if route.path == "/api/v1/friends/transfers":
                return self._json(200, service.friend_transfers_status())
            if route.path == "/api/v1/hashes":
                # What netplay can actually prove. Without this an operator
                # has no way to tell "we disagree on the dump" apart from
                # "I never audited that platform".
                return self._json(200, {
                    "count": len(service.hashes),
                    "platforms": service.hashes.platforms(),
                    "seed": service.seed_status(),
                    "detail": "Read from your library server's own hashes, "
                              "and upgraded to verified by an audit or a "
                              "verified import."})
            if route.path == "/api/v1/friends/shelf":
                # The other direction: I browse THEIR library. Operator
                # session, because this one is a person at a screen.
                return self._json(200, service.friend_shelf(
                    (query.get("peer_id") or [""])[0],
                    q=(query.get("q") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    offset=int((query.get("offset") or ["0"])[0] or 0),
                    limit=int((query.get("limit") or ["200"])[0] or 200),
                    refresh=(query.get("refresh") or [""])[0] == "1"))
            if route.path == "/api/v1/peer":
                folder = service.shared_emulators_dir()
                return self._json(200, {
                    "name": service.federation.name,
                    "url": service.federation.url,
                    "emulators_folder": str(folder or ""),
                    "bios_folder": str(service.bios_folder() or ""),
                    "bios_folder_setting": str(service.store.settings.get("bios_share_path") or ""),
                    "emulator_source": str(service.store.settings.get("emulator_source_peer") or ""),
                    "ready_to_play": service.ready_to_play_enabled(),
                    "peers": service.federation.status()})
            if route.path == "/api/v1/friends/emulators":
                return self._json(200, service.friend_emulators(
                    (query.get("peer_id") or [""])[0]))
            if route.path == "/api/v1/ecosystem":
                from .ecosystem import as_dict
                return self._json(200, {"categories": as_dict()})
            if route.path == "/api/v1/audit":
                return self._json(200, dict(service._audit_state)
                                  or {"status": "never run"})
            if route.path == "/api/v1/audit/quarantine":
                return self._json(200, service.duplicate_quarantine_state())
            if route.path == "/api/v1/audit/renames":
                return self._json(200, service.library_rename_state())
            if route.path == "/api/v1/stats":
                return self._json(200, service.stats())
            if route.path == "/api/v1/stats/summary":
                return self._json(200, service.stats_summary())
            if route.path == "/api/v1/stats/card.svg":
                theme = (query.get("theme") or ["dark"])[0]
                return self._send(200, service.stats_card_svg(theme).encode("utf-8"),
                                  "image/svg+xml", headers=(
                                      ("Content-Disposition", 'attachment; filename="romarr-stats.svg"'),
                                      ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")))
            if route.path == "/api/v1/leaderboard":
                return self._json(200, service.leaderboard((query.get("sort") or ["completed"])[0]))
            if route.path == "/api/v1/system/storage":
                return self._json(200, service.storage_status())
            if route.path == "/api/v1/switch/dbi":
                return self._json(200, service.dbi_status())
            if route.path == "/api/v1/game/art.svg":
                arg = lambda name, default="": (query.get(name) or [default])[0]  # noqa: E731
                try:
                    svg = service.game_art_svg(arg("platform"), arg("title"), arg("layout", "grid"))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                return self._send(200, svg.encode("utf-8"), "image/svg+xml", headers=(
                    ("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'"),))
            if route.path == "/api/v1/integration/info":
                return self._json(200, {
                    "name": "Cartridge (ROMarr)",
                    "version": VERSION,
                    "description": "ROMarr is a complete Cartridge implementation for game libraries",
                    "supports_resume": True,
                    "supports_multi_platform": True,
                })
            if route.path == "/api/v1/integration/requests":
                rows = (service.store.get_seerr_request(row["id"])
                        for row in list(service.store.settings.get("integration_requests") or []))
                return self._json(200, {"requests": [
                    integration_view(row) for row in rows if row is not None]})
            if route.path == "/api/v1/integration/requests/current":
                current = service.store.latest_seerr_request()
                if current is None:
                    return self._json(404, {"error": "no tracked requests"})
                return self._json(200, integration_view(current))
            if route.path == "/api/v1/game/roulette":
                raw = (query.get("status") or ["shelved"])[0]
                try:
                    pick = service.store.roulette(
                        raw.split(","), (query.get("platform") or [""])[0])
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
                if pick is None:
                    return self._json(404, {"error": f"nothing on the shelf as {raw}"})
                return self._json(200, pick)
            if route.path == "/api/v1/game/nfo":
                return self._json(200, service.game_nfo(
                    (query.get("id") or [""])[0],
                    (query.get("source") or [""])[0]))
            if route.path == "/api/v1/game/meta":
                platform = (query.get("platform") or [""])[0]
                game = (query.get("game") or [""])[0]
                if platform and game:
                    return self._json(200, service.store.game_meta(platform, game))
                return self._json(200, {"items": service.store.all_game_meta()})
            if route.path == "/api/v1/lists/offers":
                return self._json(200, service.free_game_collector.view())
            if route.path == "/api/v1/lists/owned":
                try:
                    offset = max(0, int(query.get("offset", ["0"])[0]))
                    limit = max(1, min(250, int(query.get("limit", ["100"])[0])))
                except ValueError:
                    return self._json(400, {"error": "offset and limit must be integers"})
                return self._json(200, owned_games(
                    service.store.list_items("import_lists"),
                    devices=service.store.list_items("owned_devices"),
                    q=query.get("q", [""])[0], provider=query.get("provider", [""])[0],
                    offset=offset, limit=limit))
            if route.path == "/api/v1/importlist":
                items = []
                for cfg in service.store.list_items("import_lists"):
                    # The ledger is bookkeeping, not configuration; its size
                    # is the interesting part.
                    ledger = cfg.pop("added", None) or []
                    snapshot = cfg.pop("owned_snapshot", None)
                    if snapshot is not None:
                        cfg["owned_count"] = len(snapshot["games"])
                    for secret in LIST_SECRETS:
                        if cfg.get(secret):
                            cfg[secret] = "********"
                    items.append({**cfg, "added_count": len(ledger),
                                  "unmatched_count": len(cfg.get("unmatched")
                                                         or [])})
                return self._json(200, {"items": items})
            if route.path == "/api/v1/importlist/schema":
                from .lists import NO_API_STORES
                return self._json(200, {"types": LIST_TYPES,
                                        "no_api": NO_API_STORES})
            if route.path == "/api/v1/launchers":
                return self._json(200, service.scan_launchers())
            if route.path == "/api/v1/connect/sources":
                from .connect import PASTE_SOURCES, TOKEN_SOURCES
                return self._json(200, {"token_sources": TOKEN_SOURCES,
                                        "paste_sources": PASTE_SOURCES})
            if route.path == "/oidc/login":
                # Step one: bounce the browser to the IdP. The three flow
                # values (PKCE verifier, state, nonce) go into short-lived
                # http-only cookies rather than server state, because the
                # callback arrives as a cross-site redirect that the
                # SameSite=Strict session cookie does not ride -- these are
                # Lax so they do. Generated here, never read from the caller.
                if service.oidc is None:
                    return self._oidc_error("OIDC sign-in is not configured")
                from .oidc import (COOKIE_NONCE, COOKIE_STATE, COOKIE_TTL,
                                   COOKIE_VERIFIER, generate_pkce, new_random)
                host = self.headers.get("X-Forwarded-Host") \
                    or self.headers.get("Host") or ""
                proto = self.headers.get("X-Forwarded-Proto") or ""
                redirect_uri = service.oidc_redirect_uri(host, proto)
                verifier, challenge = generate_pkce()
                state, nonce = new_random(), new_random()
                try:
                    location = service.oidc.login_url(
                        redirect_uri, state, nonce, challenge)
                except Exception as exc:          # noqa: BLE001
                    return self._oidc_error(str(exc))
                self.send_response(303)
                self.send_header("Location", location)
                for name, value in ((COOKIE_VERIFIER, verifier),
                                    (COOKIE_STATE, state),
                                    (COOKIE_NONCE, nonce)):
                    self.send_header(
                        "Set-Cookie",
                        f"{name}={value}; HttpOnly; SameSite=Lax; Path=/; "
                        f"Max-Age={COOKIE_TTL}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if route.path == "/oidc/callback":
                # Step two: the IdP sent the browser back with a code.
                return self._oidc_callback(query)
            if route.path == "/api/v1/connect/steam":
                # Step one: bounce the browser to Steam. The return URL is
                # built from the request's own host so it works on a LAN
                # address and behind a proxy alike, without configuration.
                from .connect import steam_login_url

                host = self.headers.get("X-Forwarded-Host") \
                    or self.headers.get("Host") or "localhost"
                scheme = self.headers.get("X-Forwarded-Proto") or "http"
                base = f"{scheme}://{host}"
                state = service.connect_states.issue()
                self.send_response(303)
                self.send_header(
                    "Location",
                    steam_login_url(
                        f"{base}/api/v1/connect/steam/return?state={state}",
                        realm=base))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            if route.path == "/api/v1/connect/steam/return":
                # Step two: Steam has sent the browser back. Verify what it
                # asserted with Steam itself before believing any of it.
                from .connect import steam_verify

                if not service.connect_states.spend(
                        (query.get("state") or [""])[0]):
                    body = ("<h2>That sign-in link has expired</h2>"
                            "<p>Start again from Lists. "
                            "<a href='/#lists'>Back</a></p>")
                    return self._send(400, body.encode(),
                                      "text/html; charset=utf-8")
                steam_id = steam_verify(query)
                if not steam_id:
                    body = ("<h2>Steam sign-in could not be verified</h2>"
                            "<p>Nothing was connected. "
                            "<a href='/#lists'>Back to Lists</a></p>")
                    return self._send(400, body.encode(),
                                      "text/html; charset=utf-8")
                out = service.connect_steam(steam_id)
                body = (f"<h2>Steam connected</h2><p>{out['message']}</p>"
                        "<p><a href='/#lists'>Back to Lists</a></p>"
                        # A page, not a redirect: Steam started this
                        # navigation, so only a hop our page starts carries
                        # the Strict session cookie (as /oidc/callback, #235).
                        "<script>location.replace('/#lists')</script>")
                return self._send(200, body.encode(),
                                  "text/html; charset=utf-8")
            if route.path == "/api/health" and not self._authorised():
                # Liveness needs one bit. The full report names library paths,
                # client URLs and counts, and this endpoint is reachable
                # without a credential so the container HEALTHCHECK works --
                # which made all of that free reconnaissance for anyone who
                # could reach the port.
                return self._json(200, {"ok": True})
            if route.path == "/api/health":
                return self._json(200, service.health())
            if route.path == "/api/platforms":
                return self._json(200, service.platform_directory())
            if route.path == "/api/v1/players":
                return self._json(200, service.player_directory())
            if route.path == "/api/v1/play":
                # `file` is the only required parameter, and a bare extension
                # is a legitimate value for it -- that is the shape a library
                # server reports. `missing=1` asks the question that matters
                # on a catalogued library: the row exists, the bytes do not.
                name = (query.get("file") or [""])[0].strip()
                if not name:
                    return self._json(400, {"error": "file is required"})
                missing = (query.get("missing") or [""])[0].strip().lower()
                return self._json(200, service.play_for(
                    name, (query.get("platform") or [""])[0],
                    present=missing not in ("1", "true", "yes")))
            if route.path == "/api/queue":
                return self._json(200, [asdict(i) for i in service.queue])
            if route.path == "/api/v1/release/linked":
                game = (query.get("game") or [""])[0].strip()
                if not game:
                    return self._json(400, {"error": "game is required", "items": []})
                return self._json(200, service.linked_candidates(
                    game, (query.get("platform") or [""])[0]))
            if route.path == "/api/v1/release":
                game = (query.get("game") or [""])[0].strip()
                if not game:
                    return self._json(400, {"error": "game is required"})
                return self._json(200, service.candidates(
                    game, (query.get("platform") or [""])[0]))
            if route.path == "/api/v1/hub/plugins":
                return self._json(200, hub.plugins())
            if route.path in ("/api/v1/hub/plugin/detail", "/api/v1/hub/plugin/sync"):
                slug = (query.get("slug") or [""])[0].strip()
                if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
                    return self._json(400, {"error": "a plugin slug is required"})
                if route.path == "/api/v1/hub/plugin/sync":
                    return self._json(200, plugin_dashboard.sync_status(slug))
                result = plugin_dashboard.detail(slug)
                return self._json(200 if result.get("ok") else 404, result)
            if route.path == "/api/v1/hub/igir":
                return self._json(200, hub.igir_status(settings=service.store.settings))
            if route.path.startswith("/netplay/invite/"):
                from .netplay_invites import render_public_invite_html
                token = route.path[len("/netplay/invite/"):].strip("/")
                inv = service.netplay_invites.get_by_token(token)
                if inv is None:
                    return self._send(404, b"<!doctype html><meta charset='utf-8'><title>Invite not found</title><body style='background:#0d1117;color:#e6edf3;font:16px system-ui;padding:40px'><h2>Invitation not found or expired</h2></body>", "text/html; charset=utf-8")
                return self._send(200, render_public_invite_html(inv).encode("utf-8"), "text/html; charset=utf-8")
            if route.path == "/api/v1/netplay/types":
                from .netplay_invites import SESSION_TYPES
                return self._json(200, {"ok": True, "types": list(SESSION_TYPES)})
            if route.path == "/api/v1/netplay/invites":
                host_hdr = self.headers.get("Host") or ""
                proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
                base_url = f"{proto}://{host_hdr}" if host_hdr else ""
                items = service.netplay_invites.list_invites(
                    status=(query.get("status") or [""])[0],
                    session_type=(query.get("session_type") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    include_expired=(query.get("include_expired") or ["1"])[0] not in ("0", "false"),
                    base_url=base_url,
                )
                return self._json(200, {"ok": True, "invites": items, "count": len(items)})
            if route.path == "/api/v1/trailers/search":
                from .netplay_invites import query_game_trailers_plugin
                hub_home = getattr(service.hub, "home", None) if getattr(service, "hub", None) else None
                return self._json(200, query_game_trailers_plugin(
                    hub_home=hub_home,
                    game=(query.get("game") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    limit=int((query.get("limit") or ["8"])[0] or 8),
                ))
            if route.path == "/api/v1/communities/discover":
                from .netplay_invites import query_game_communities_plugin
                mode = (query.get("mode") or ["search"])[0]
                lib_games = None
                if mode == "library":
                    try:
                        lib_games = service.library_items()
                    except Exception:
                        lib_games = []
                hub_home = getattr(service.hub, "home", None) if getattr(service, "hub", None) else None
                return self._json(200, query_game_communities_plugin(
                    hub_home=hub_home,
                    game=(query.get("game") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    query=(query.get("q") or [""])[0],
                    kind=(query.get("kind") or [""])[0],
                    mode=mode,
                    library_games=lib_games,
                    limit=int((query.get("limit") or ["14"])[0] or 14),
                ))
            if route.path == "/api/v1/discords/discover":
                from .netplay_invites import query_discover_discords_plugin
                mode = (query.get("mode") or ["search"])[0]
                lib_games = None
                if mode == "library":
                    cached = service._library_cache[0] if getattr(service, "_library_cache", None) else []
                    lib_games = [
                        {"name": getattr(g, "name", "") or (g.get("name", "") if isinstance(g, dict) else ""),
                         "platform": getattr(g, "platform", "") or (g.get("platform", "") if isinstance(g, dict) else "")}
                        for g in (cached or [])[:5000]
                    ]
                try:
                    lim = int((query.get("limit") or ["12"])[0] or 12)
                except ValueError:
                    lim = 12
                return self._json(200, query_discover_discords_plugin(
                    hub_home=hub.HOME,
                    game=(query.get("game") or [""])[0],
                    platform=(query.get("platform") or [""])[0],
                    query=(query.get("q") or [""])[0],
                    category=(query.get("category") or [""])[0],
                    netplay_only=(query.get("netplay_only") or [""])[0].lower() in ("1", "true", "yes"),
                    mode=mode,
                    library_games=lib_games,
                    limit=lim,
                ))
            if route.path == "/api/v1/hub/exo2romm":
                return self._json(200, hub.exo2romm_status())
            if route.path == "/api/v1/hub/compressatorium":
                return self._json(200, _compressatorium_status(service))
            if route.path == "/api/v1/conversion/formats":
                return self._json(*conversion_api.formats(query))
            if route.path == "/api/v1/conversion/runs":
                return self._json(*conversion_api.runs(service, query))
            if route.path == "/api/v1/hub/mdm":
                return self._json(200, _mdm_status())
            if route.path == "/api/v1/arcade-punks":
                return self._json(200, _arcade_punks_status(service))
            if route.path == "/api/v1/arcade-punks/search":
                from . import arcade_punks
                try:
                    limit = int(query.get("limit", ["25"])[0] or 25)
                except ValueError:
                    return self._json(400, {"error": "limit must be a number"})
                return self._json(200, arcade_punks.search(
                    query.get("q", [""])[0], limit=limit))
            if route.path == "/api/v1/hub/fleet":
                return self._json(200, hub.fleet_profiles())
            if route.path == "/api/v1/chat/config":
                from . import chat_agent
                return self._json(200, chat_agent.public_config(service))
            if route.path == "/api/v1/chat/history":
                from . import chat_agent
                return self._json(200, chat_agent.view_history(service, self._chat_identity()))
            if route.path == "/api/v1/mcp":
                from . import mcp
                if "text/event-stream" in self.headers.get("Accept", ""):
                    return mcp.http(self, service)
                return self._json(200, hub.mcp_manifest())
            if route.path == "/api/v1/moonlight":
                return self._json(200, service.moonlight_status())
            if route.path == "/api/v1/hub/status":
                # Whether plugins are confined is the most useful thing to
                # know before installing one, so it travels with the
                # availability answer instead of hiding in a startup log.
                confined, why = hub.sandbox_state()
                searchable = hub.searchable_plugins()
                lane_ready = service._hub_enabled()
                minerva_ready = service._minerva_search_ready(searchable)
                return self._json(200, {"available": hub.available(),
                                        "sandboxed": confined,
                                        "sandbox_detail": why,
                                        "archive_org_auth": hub.archive_org_auth_status(),
                                        "compressatorium": _compressatorium_status(service),
                                        "mdm": _mdm_status(),
                                        "arcade_punks": _arcade_punks_status(service),
                                        "discord_bot": service.discord_bot.status(),
                                        "cartridge": _cartridge_install_status(service.store.path.parent),
                                        "flaresolverr_configured": bool(hub.flaresolverr_url()),
                                        "searchable_plugins": searchable,
                                        "browser_search_plugins": [
                                            slug for slug in searchable
                                            if slug in hub.BROWSER_ONLY_SEARCH_PLUGINS],
                                        "minerva_search_ready": minerva_ready,
                                        "acquisition": ("ready" if lane_ready
                                                        else "selective" if minerva_ready
                                                        else "no ROM Hub download client configured"
                                                        if searchable else
                                                        "no enabled plugin declares search")})
            if route.path == "/api/search":
                game = (query.get("game") or [""])[0]
                if not game:
                    return self._json(400, {"error": "game is required"})
                return self._json(200, service.search(game, (query.get("platform") or [""])[0]))
            if is_portal_subpath(route.path):
                return self._serve_portal_proxy(
                    target="", sub_path=self.path, method="GET")
            return self._json(404, {"error": "not found"})

        def _serve_portal_proxy(self, target: str, sub_path: str,
                                method: str = "GET", body: bytes | None = None):
            upgrade = self.headers.get("Upgrade", "")
            if upgrade and method == "GET":
                return self._serve_portal_socket(target, sub_path)
            res = service.proxy_portal(
                target,
                sub_path,
                # Static portal assets are reachable without signing in to
                # ROMarr. Those requests are relayed bare: the stored library
                # credential and session belong to signed-in users only.
                with_credentials=self._authorised(),
                method=method,
                body=body,
                content_type=self.headers.get("Content-Type", ""),
                accept=self.headers.get("Accept", ""),
                range_header=self.headers.get("Range", ""),
            )
            code, ctype, raw = res[0], res[1], res[2]
            resp_headers = getattr(res, "headers", {})
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            for hdr in ("Content-Range", "Accept-Ranges", "ETag", "Last-Modified",
                        "Content-Disposition", "Access-Control-Allow-Origin"):
                if hdr in resp_headers:
                    self.send_header(hdr, resp_headers[hdr])
            # RomM uses these headers on its standalone emulator pages to
            # make SharedArrayBuffer available for threaded cores.
            if code == 200 and ctype.startswith("text/html"):
                self.send_header("Cache-Control", "no-store")
                for name, value in (("Cross-Origin-Opener-Policy", "same-origin"),
                                    ("Cross-Origin-Embedder-Policy", "require-corp")):
                    if resp_headers.get(name) == value:
                        self.send_header(name, value)
            if code == 200 and (sub_path.startswith("/assets/") or "/loader.js" in sub_path):
                self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            return self.wfile.write(raw)

        def _serve_portal_socket(self, target: str, sub_path: str):
            """Upgrade a same-origin, signed-in Socket.IO request to its library."""
            from base64 import b64encode
            from requests.cookies import get_cookie_header
            from urllib.parse import urlsplit

            self.close_connection = True
            if not self._authorised():
                return self._json(401, {"error": "unauthorised"})
            key = self.headers.get("Sec-WebSocket-Key", "")
            if (self.request_version != "HTTP/1.1"
                    or self.headers.get("Upgrade", "").lower() != "websocket"
                    or "upgrade" not in portal_socket.connection_tokens(self.headers.get("Connection", ""))
                    or self.headers.get("Sec-WebSocket-Version", "") != portal_socket.WS_VERSION
                    or not portal_socket.valid_key(key)
                    or self.headers.get("Content-Length", "0") != "0"
                    or self.headers.get("Transfer-Encoding")
                    or not portal_socket.valid_path(sub_path)):
                return self._json(400, {"error": "invalid library WebSocket upgrade"})
            proxies = service._env.get("ROMARR_TRUSTED_PROXIES", "").split(",")
            forwarded = (self.headers.get("X-Forwarded-Proto", "")
                         if trusted_peer(self.client_address[0], proxies) else "")
            if not portal_socket.origin_allowed(
                    self.headers.get("Origin", ""), self.headers.get("Host", ""), forwarded,
                    str(service.store.settings.get("public_url") or ""),
                    "https" if isinstance(self.connection, ssl.SSLSocket) else "http"):
                return self._json(403, {"error": "library WebSocket origin refused"})
            try:
                offered = portal_socket.protocols(self.headers.get("Sec-WebSocket-Protocol", ""))
                parts = urlsplit(target or service.active_portal_url())
            except ValueError:
                return self._json(400, {"error": "invalid library WebSocket request"})
            origin = f"{parts.scheme}://{parts.netloc}"
            credentials = service._portal_targets().get(origin)
            if credentials is None:
                return self._json(403, {"error": "not a configured library origin"})
            if not portal_socket.CONNECTIONS.acquire(blocking=False):
                return self._json(503, {"error": "too many library WebSocket connections"})
            try:
                headers = {}
                try:
                    username, password = credentials.get("username"), credentials.get("password")
                    if username and password:
                        basic = b64encode(f"{username}:{password}".encode("latin-1")).decode("ascii")
                        headers["Authorization"] = f"Basic {basic}"
                    elif credentials.get("api_key"):
                        api_key = credentials["api_key"]
                        headers.update({"Authorization": f"Bearer {api_key}", "X-Api-Key": api_key})
                    session = getattr(service, "_portal_sessions", {}).get(origin)
                    if session is not None:
                        cookie = get_cookie_header(
                            session.cookies, requests.Request("GET", origin + sub_path).prepare())
                        if cookie:
                            headers["Cookie"] = cookie
                    upstream, protocol, frames = portal_socket.open_upstream(
                        origin, sub_path, key, offered, headers)
                except (OSError, ValueError, http_client.HTTPException, portal_socket.HandshakeError) as exc:
                    log.warning("library WebSocket handshake failed (%s)", type(exc).__name__)
                    return self._json(502, {"error": "library WebSocket handshake failed"})
                try:
                    header = ("HTTP/1.1 101 Switching Protocols\r\n"
                              "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {portal_socket.accept_key(key)}\r\n")
                    if protocol:
                        header += f"Sec-WebSocket-Protocol: {protocol}\r\n"
                    self.wfile.write((header + "\r\n").encode("ascii"))
                    self.wfile.flush()
                    portal_socket.relay(self.connection, upstream.sock, frames)
                except OSError:
                    pass
                finally:
                    upstream.close()
            finally:
                portal_socket.CONNECTIONS.release()

        def _post(self):
            """Dispatch POST requests, coordinating configuration writes and reloads."""
            route = urlparse(self.path)
            query = parse_qs(route.query)
            length = int(self.headers.get("Content-Length") or 0)
            if route.path.startswith("/api/v1/update/lxc/") and not 0 < length <= 4096:
                return self._json(413, {"error": "Invalid LXC update request size"})
            if route.path.startswith("/api/v1/soundtracks/") and (length < 0 or length > 65536):
                return self._json(413, {"error": "Soundtrack request exceeds size limit"})
            if route.path in ("/api/v1/chat", "/api/v1/chat/confirm", "/api/v1/chat/config",
                              "/api/v1/chat/models", "/api/v1/chat/test"):
                return self._chat_post(route.path, length)
            if route.path.startswith("/api/v1/cloud/"):
                return self._cloud_post(route.path, length)
            if (route.path == "/api/v1/plugins/builtin/toggle"
                    or route.path.startswith("/api/v1/handheld/")):
                return self._handheld_post(route.path, length)








            if route.path == "/api/v1/portal/proxy":
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target=(query.get("url") or [""])[0],
                    sub_path=(query.get("path") or [""])[0],
                    method="POST",
                    body=raw_body,
                )
            if is_portal_subpath(route.path):
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target="", sub_path=self.path, method="POST", body=raw_body)
            # The capture body is assembled by a web page, so its size is
            # checked before it is read rather than after. `read(length)` on a
            # declared gigabyte allocates a gigabyte first and refuses second,
            # which is not a refusal. Only this route is bounded here: a
            # restore legitimately posts a large backup, and a blanket cap
            # would break it.
            # Base64 grows an image by a third; leave room for the JSON around it.
            if (route.path == "/api/v1/backlog/screenshot"
                    and length > SCREENSHOT_MAX_BYTES * 4 // 3 + 64 * 1024):
                self._discard(length)
                return self._json(413, {"error": "Screenshots can be at most 8 MB"})
            if route.path == "/api/v1/lists/device" and length > DEVICE_REPORT_MAX_BYTES:
                self._discard(length)
                return self._json(413, {"error": "Device report is too large"})
            if (route.path == "/api/v1/capture"
                    and length > CAPTURE_MAX_BODY):
                # Drained in chunks and thrown away rather than read whole.
                # That is the distinction that matters: discarding as it
                # arrives costs one buffer no matter what was declared, while
                # `read(length)` costs whatever the caller claimed. Draining
                # at all is `_drain`'s reasoning -- a POST has already sent its
                # body, and replying without reading it aborts the connection
                # so the caller never sees the refusal. Verified: skipping
                # this gave the poster a dropped socket instead of a 413.
                self._discard(length)
                self.send_response(413)
                self.send_header("Content-Type", "application/json")
                refusal = json.dumps({
                    "error": "capture too large",
                    "limit_bytes": CAPTURE_MAX_BODY,
                    "detail": "post the page in smaller batches",
                }).encode()
                self.send_header("Content-Length", str(len(refusal)))
                self.end_headers()
                return self.wfile.write(refusal)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "invalid json"})

            if route.path.startswith("/api/v1/soundtracks/") and not isinstance(body, dict):
                return self._json(400, {"error": "expected a JSON object"})
            if route.path == "/api/v1/themes":
                # One route, like saved Discover filters: {"theme"} saves or
                # replaces a theme of your own, {"theme", "check": true} only
                # validates it (the editor's live readability check),
                # {"theme", "fix": true} returns it with unreadable text
                # colours moved to their nearest readable shade (nothing is
                # saved), and {"id", "delete": true} removes one.
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                try:
                    if body.get("delete"):
                        themes = ui_themes.delete(service.store.settings, body.get("id"))
                        service.store.update_settings({ui_themes.SETTING_KEY: themes})
                        return self._json(200, {"custom": themes})
                    if body.get("fix"):
                        fixed, changed = ui_themes.autofix(body.get("theme"))
                        return self._json(200, {"ok": True, "theme": fixed,
                                                "changed": changed})
                    if body.get("check"):
                        return self._json(200, {"ok": True,
                                                "theme": ui_themes.normalize(body.get("theme"))})
                    themes = ui_themes.save(service.store.settings, body.get("theme"))
                except KeyError:
                    return self._json(404, {"error": "no theme of yours has that id"})
                except ui_themes.ThemeError as exc:
                    return self._json(400, {"error": exc.problems[0], "problems": exc.problems})
                service.store.update_settings({ui_themes.SETTING_KEY: themes})
                saved = next(t for t in themes if t["id"] == body["theme"]["id"])
                return self._json(200, {"saved": dict(saved, source="custom", plain=False),
                                        "custom": themes})
            if route.path == "/api/v1/discover/saved":
                # One route for save and delete so the spec stays one path:
                # {"name", "filter"} saves or replaces, {"name", "delete": true}
                # removes.
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                try:
                    if body.get("delete"):
                        items = discover_saved.delete(service.store.settings, body.get("name"))
                    else:
                        items = discover_saved.save(service.store.settings,
                                                    body.get("name"), body.get("filter"))
                except KeyError:
                    return self._json(404, {"error": "no saved filter by that name"})
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                service.store.update_settings({discover_saved.SETTING_KEY: items})
                return self._json(200, {"items": items, "max": discover_saved.MAX_SAVED})
            if route.path == "/api/v1/soundtracks/undo":
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                return self._soundtrack_reply(lambda: service.soundtrack_undo(str(body.get("id") or "")))

            if route.path == "/api/v1/soundtracks/library/add":
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                return self._soundtrack_reply(lambda: service.soundtrack_library_add(
                    str(body.get("id") or ""), body.get("album")))

            if route.path == "/api/v1/soundtracks/dups/unmerge":
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                return self._soundtrack_reply(lambda: service.soundtrack_dups_unmerge(str(body.get("id") or "")))

            if route.path == "/api/v1/soundtracks/dups/merge":
                if (not isinstance(body, dict) or not isinstance(body.get("drop"), list)
                        or not all(isinstance(i, (str, int)) for i in body["drop"])):
                    return self._json(400, {"error": "keep and drop (a list of game ids) are required"})
                return self._soundtrack_reply(lambda: service.soundtrack_dups_merge(
                    str(body.get("keep") or ""), [str(i) for i in body["drop"]]))

            if route.path == "/api/v1/soundtracks/dups/scan":
                return self._soundtrack_reply(lambda: service.soundtrack_dups_scan(str(body.get("library") or "")))

            if route.path == "/api/v1/soundtracks/torrents/cancel":
                return self._soundtrack_reply(lambda: service.soundtrack_watch_cancel(
                    str((body or {}).get("id") or "")))

            if route.path == "/api/v1/soundtracks/torrents/grab":
                if not isinstance(body, dict) or not body.get("release"):
                    return self._json(400, {"error": "id and release are required"})
                return self._soundtrack_reply(lambda: service.soundtrack_torrent_grab(
                    str(body.get("id") or ""), str(body["release"])))

            if route.path == "/api/v1/soundtracks/download":
                if not isinstance(body, dict) or not isinstance(body.get("candidate"), dict):
                    return self._json(400, {"error": "id, candidate and format are required"})
                return self._soundtrack_reply(lambda: service.soundtrack_download(
                    str(body.get("id") or ""), body["candidate"], str(body.get("format") or ""),
                    force=body.get("force") is True))

            if route.path in ("/api/v1/update/lxc/check", "/api/v1/update/lxc/apply"):
                from . import lxc_update

                cookies = parse_cookies(self.headers.get("Cookie", ""))
                if not service.auth.enabled or not service.auth.authorised(self.headers, {}, cookies):
                    return self._json(403, {"error": "Explicit ROMarr authentication is required."})
                if not isinstance(body, dict):
                    return self._json(400, {"error": "Expected an object"})
                try:
                    result = (service.check_lxc_channel(body.get("channel"), body.get("check_id"))
                              if route.path.endswith("/check") else service.apply_lxc_channel(body))
                except lxc_update.NoChannelBuild as exc:
                    return self._json(409, {"ok": False, "error": str(exc), "code": "no_channel_build"})
                except lxc_update.ServiceOwnershipError as exc:
                    return self._json(409, {"ok": False, "error": str(exc), "code": "lxc_service_mismatch"})
                except ValueError as exc:
                    log.warning("LXC update request stopped (%s)", type(exc).__name__)
                    return self._json(409, {"ok": False, "error": str(exc)})
                except subprocess.TimeoutExpired:
                    log.warning("LXC update request did not receive a launch reply")
                    return self._json(409, {"ok": False,
                                            "error": "ROMarr couldn’t confirm whether the update started.",
                                            "code": "launch_unconfirmed"})
                except (OSError, subprocess.SubprocessError) as exc:
                    log.warning("LXC update request failed (%s)", type(exc).__name__)
                    return self._json(409, {"ok": False, "error": "ROMarr couldn’t confirm whether the update finished."})
                return self._json(200, result)
            if route.path in ("/api/v1/update/pr", "/api/v1/update/pr/apply", "/api/v1/update/pr/restore"):
                try:
                    if not isinstance(body, dict):
                        raise ValueError("Expected an object")
                    if route.path.endswith(("/apply", "/restore")):
                        result = service.run_preview_request(
                            body, restore=route.path.endswith("/restore"),
                            request_id=self.headers.get("X-ROMarr-Preview-Request", ""),
                            guard=self.headers.get("X-ROMarr-Preview-Guard", ""))
                    else:
                        result = release_controls.inspect_pr(body.get("number"))
                    return self._json(200, result)
                except (ValueError, OSError, subprocess.SubprocessError, requests.RequestException) as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/capture":
                # Catalogue rows the operator's own browser saw, from a site no
                # HTTP client can read. Authenticated by the same gate as every
                # other route and deliberately NOT on OPEN_PATHS: the extension
                # holds the operator's API key because the operator pasted it
                # in, which is a credential rather than an exemption.
                try:
                    report = capture_ingest(
                        body, directory=capture_index_dir(
                            service._env, service.store.path))
                except CaptureRejected as exc:
                    # Malformed input is refused whole. Storing the good half
                    # of a payload that lied about the rest would put rows in
                    # the index that nobody could account for.
                    return self._json(400, {"ok": False, "error": str(exc)})
                return self._json(200, report)
            if route.path == "/api/v1/blocklist":
                # A release is blocked by identity, so a title the indexer
                # rewrites tomorrow is still the same block.
                from .selection import Release as _Release

                release = _Release(
                    title=str(body.get("title") or ""),
                    size=int(body.get("size") or 0), seeders=0,
                    categories=(), download_url=str(body.get("url") or ""),
                    protocol="torrent",
                    indexer=str(body.get("indexer") or ""))
                return self._json(200, service.block(
                    release, str(body.get("reason") or "")))
            if route.path == "/api/v1/extension/downloads":
                from .extension_downloads import ExtensionDownloadManager
                with service._lock:
                    mgr = getattr(service, "_ext_dl_mgr", None)
                    if mgr is None:
                        mgr = ExtensionDownloadManager()
                        service._ext_dl_mgr = mgr
                try:
                    return self._json(200, mgr.start_batch(
                        service,
                        body.get("items") or [],
                        page_url=str(body.get("page_url") or ""),
                        page_title=str(body.get("page_title") or ""),
                        platform=str(body.get("platform") or ""),
                        destination=str(body.get("destination") or ""),
                    ))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/extension/completed":
                from .extension_downloads import ExtensionDownloadManager
                with service._lock:
                    mgr = getattr(service, "_ext_dl_mgr", None)
                    if mgr is None:
                        mgr = ExtensionDownloadManager()
                        service._ext_dl_mgr = mgr
                try:
                    return self._json(200, mgr.record_completed(
                        service,
                        body.get("items") or [],
                        platform=str(body.get("platform") or ""),
                        adopt=bool(body.get("adopt")),
                    ))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/restore":
                try:
                    settings, warning = read_backup(body)
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                with service._metadata_lock:
                    # Keep restore preferences serialized with update launch.
                    try:
                        with service._lock:
                            service.store.restore_settings(settings)
                    except ValueError as exc:
                        return self._json(400, {"error": str(exc)})
                    except OSError:
                        return self._json(503, {"error": "Couldn’t save the restored settings."})
                    service.reload_metadata()
                    service.reload_clients()
                    service.reload_libraries()
                return self._json(200, {"ok": True, "warning": warning})
            if route.path == "/api/v1/collection/start":
                return self._json(200, service.collection_start(
                    str(body.get("dat") or ""),
                    str(body.get("platform") or ""),
                    int(body.get("per_pass") or 5),
                    one_game_one_rom=bool(body.get("one_game_one_rom", True)),
                    regions=body.get("regions") or None,
                    translation_policy=body.get("translation_policy") or None,
                    translation_langs=body.get("translation_langs") or None,
                    preferred_languages=(
                        body.get("preferred_languages")
                        if body.get("preferred_languages") is not None
                        else None),
                    region_mode=body.get("region_mode") or None,
                    exclude=body.get("exclude")
                    if body.get("exclude") is not None else None))
            if route.path == "/api/v1/collection/source/plan":
                return self._json(200, service._collection_source_plan(
                    str(body.get("client_id") or ""),
                    str(body.get("torrent_hash") or ""),
                    str(body.get("dat") or ""),
                    str(body.get("platform") or ""),
                    int(body.get("cap_bytes") or 0)))
            if route.path == "/api/v1/collection/source/start":
                return self._json(200, service.collection_source_start(
                    str(body.get("client_id") or ""),
                    str(body.get("torrent_hash") or ""),
                    str(body.get("dat") or ""),
                    str(body.get("platform") or ""),
                    int(body.get("cap_bytes") or 0)))
            if route.path == "/api/v1/collection/source/step":
                return self._json(200, service.collection_source_step(
                    str(body.get("id") or "")))
            if route.path == "/api/v1/collection/source/control":
                return self._json(200, service.collection_source_control(
                    str(body.get("id") or ""),
                    str(body.get("action") or "")))
            if route.path == "/api/v1/collection/step":
                return self._json(200, service.collection_step(
                    str(body.get("id") or "")))
            if route.path == "/api/v1/collection/control":
                return self._json(200, service.collection_control(
                    str(body.get("id") or ""), str(body.get("action") or "")))
            if route.path == "/api/v1/collection/reconcile":
                return self._json(200, service.reconcile_platform(
                    str(body.get("platform") or "")))
            if route.path == "/api/v1/manualimport":
                # The action half of Manual Import. GET scans and reports;
                # this adopts one file the operator picked, with their
                # platform choice winning over ROMarr's guess.
                return self._json(200, service.adopt(
                    str(body.get("path") or ""),
                    str(body.get("platform") or ""),
                    force=bool(body.get("force"))))
            if route.path == "/api/v1/metadataprovider":
                secrets = set(METADATA_SECRET_FIELDS)
                if not isinstance(body, dict):
                    return self._json(400, {"error": "invalid provider configuration"})
                with service._metadata_lock:
                    cfg = dict(body)
                    old_cfg = None
                    if cfg.get("id"):
                        old_cfg = service.store.get_item("metadata_providers",
                                                         str(cfg["id"]))
                        if old_cfg is None:
                            return self._json(404, {"error": "metadata provider no longer exists"})
                    for key in secrets:
                        supplied = cfg.get(key, "")
                        if supplied == "********":
                            if not old_cfg or old_cfg.get(key, "") in ("", "********"):
                                return self._json(400, {
                                    "error": "masked credential has no saved value"})
                            cfg[key] = old_cfg[key]
                        elif supplied == "" and old_cfg:
                            # The editor omits/clears redacted secrets when
                            # editing a different field: preserve saved values.
                            cfg[key] = old_cfg.get(key, "")
                    try:
                        saved = service.save_metadata_provider(cfg)
                    except (RecursionError, TypeError, ValueError, OverflowError):
                        return self._json(400, {
                            "error": "invalid metadata provider configuration"})
                return self._json(200, {k: ("********" if k in secrets and v
                                            else v)
                                        for k, v in saved.items()})
            if route.path == "/api/v1/totp/enroll":
                from .totp import backup_codes, new_secret, provisioning_uri
                secret = new_secret()
                codes = backup_codes()
                service.store.settings["_totp_secret"] = secret
                service.store.settings["_totp_backup"] = codes
                service.store.save()
                from .totp import Totp as _Totp
                service.auth.totp = _Totp(secret=secret, backup=codes)
                return self._json(200, {
                    "secret": secret,
                    "uri": provisioning_uri(secret, account="romarr"),
                    "backup_codes": codes,
                    "note": "Scan the URI or enter the secret in any TOTP "
                            "app. Codes are asked for at sign-in from now "
                            "on; the backup codes are single-use."})
            if route.path == "/api/v1/totp/disable":
                service.store.settings["_totp_secret"] = ""
                service.store.settings["_totp_backup"] = []
                service.store.save()
                from .totp import Totp as _Totp
                service.auth.totp = _Totp(secret="", backup=[])
                return self._json(200, {"ok": True, "enabled": False})
            if route.path == "/api/v1/connection":
                secrets = {"url", "urls", "token", "password", "key", "secret"}
                cfg = dict(body or {})
                if cfg.get("id"):
                    old_cfg = service.store.get_item("connections",
                                                     str(cfg["id"])) or {}
                    for key in secrets:
                        if cfg.get(key) in ("********", ""):
                            cfg[key] = old_cfg.get(key, "")
                if not cfg.get("events"):
                    cfg.pop("events", None)   # absent means every event
                secret = str(cfg.get("secret") or "")
                if secret and len(secret) < 16:
                    return self._json(400, {"error": "A webhook signing secret "
                                                     "needs at least 16 characters."})
                saved = service.store.put_item("connections", cfg)
                service.reload_policy()
                return self._json(200, {k: ("********" if k in secrets and v
                                            else v)
                                        for k, v in saved.items()})
            if route.path == "/api/v1/metadataprovider/test":
                from .metadata import PROVIDERS as _MP
                spec = _MP.get(str(body.get("type") or "").lower())
                if spec is None:
                    return self._json(400, {"ok": False,
                                            "message": "unknown provider"})
                cfg = dict(body or {})
                if cfg.get("id"):
                    old_cfg = service.store.get_item("metadata_providers",
                                                     str(cfg["id"])) or {}
                    for key in METADATA_SECRET_FIELDS:
                        # Absent as well as masked, so testing a saved
                        # provider by id alone reports on the credential
                        # that is stored rather than on an empty one.
                        if cfg.get(key, "") in ("********", ""):
                            cfg[key] = old_cfg.get(key, "")
                    # Identity fields that are not secret (ScreenScraper's
                    # dev_id, a username) come back too when the request left
                    # them out; a value the form sent is kept as sent.
                    for key, value in old_cfg.items():
                        cfg.setdefault(key, value)
                try:
                    info = (spec["lookup"](cfg, "Chrono Trigger", {"platform": "snes"})
                            if spec.get("context") else
                            spec["lookup"](cfg, "Chrono Trigger"))
                except Exception as exc:
                    return self._json(200, {
                        "ok": False,
                        "message": f"lookup failed: {exc.__class__.__name__}"})
                found = bool(getattr(info, "found", False))
                return self._json(200, {
                    "ok": found,
                    "message": ("found Chrono Trigger -- the key works"
                                if found else
                                "the provider answered but found nothing -- "
                                "check the key")})
            if route.path == "/api/v1/peer/invite":
                # Pick up a public URL set since startup, so the operator
                # does not have to restart to mint a usable invitation.
                # ensure_scheme: a Settings value typed without "https://"
                # still mints a link parse_invite_link will accept.
                from .federation import ensure_scheme
                configured = ensure_scheme(str(
                    service.store.settings.get("public_url") or ""))
                if configured:
                    service.federation.url = configured
                invite = service.federation.invite(
                    name=str(body.get("name") or service.federation.name))
                payload = {
                    # The link is safe to send anywhere a link goes, because
                    # it authorises nothing. The code is the credential and
                    # is deliberately NOT in the link.
                    "link": invite.link(),
                    "code": invite.code_display,
                    "code_expires_in": invite.code_expires_in(),
                    "invite": invite.blob(),
                    "note": "Send the link however you like -- it carries no "
                            "secret. Send the code separately if you can: by "
                            "voice, by text, in another app. It works once, "
                            "expires in 15 minutes, and you still confirm the "
                            "peer here before they can see anything."}
                if not service.federation.url:
                    # An invitation with no address is a dead end: the
                    # friend's server has nowhere to call back to, and the
                    # failure would surface much later as a silent nothing.
                    payload["warning"] = (
                        "This invitation carries no address for your server, "
                        "so your friend's ROMarr cannot call you back. Set "
                        "your public URL under Settings -> General, then mint "
                        "a fresh invitation.")
                return self._json(200, payload)
            if route.path == "/api/v1/peer/redeem":
                try:
                    peer = service.federation.redeem(body.get("invite") or {})
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                service.save_peers()
                return self._json(200, {"peer_id": peer.peer_id,
                                        "name": peer.name})
            if route.path == "/api/v1/peer/claim":
                # The link-and-code path, from the redeeming side. Unlike
                # /redeem this one goes over the network, because a claim
                # code is not a token: it has to be exchanged with the
                # server that minted it before anything is worth storing.
                result = service.claim_invitation(
                    str(body.get("link") or ""), str(body.get("code") or ""))
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/peer/accept":
                # Called BY a peer redeeming my invitation, so it carries
                # the one-time secret -- or the short claim code, which is
                # the same invitation reached by the other door -- rather
                # than a session.
                try:
                    peer = service.federation.accept(
                        str(body.get("peer_id") or ""),
                        str(body.get("secret") or ""),
                        name=str(body.get("name") or "peer"),
                        url=str(body.get("url") or ""))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                service.save_peers()
                return self._json(200, {
                    "peer_id": peer.peer_id,
                    # The long token, handed back to the caller that just
                    # proved it holds this invitation. The blob path already
                    # had it; the claim-code path arrives with eight
                    # characters and needs the durable credential from
                    # somewhere, and this exchange -- short code in, long
                    # token out, once, over the wire -- is that somewhere.
                    # It is not a leak: nobody reaches this line without a
                    # credential for this exact invitation, and the token it
                    # returns opens nothing until the operator confirms.
                    "token": peer.token,
                    "confirmed": peer.confirmed,
                    "name": service.federation.name,
                    "url": service.federation.url,
                    "note": "held until the operator confirms it"})
            if route.path == "/api/v1/peer/confirm":
                try:
                    peer = service.federation.confirm(
                        str(body.get("peer_id") or ""))
                except ValueError as exc:
                    return self._json(404, {"error": str(exc)})
                service.save_peers()
                return self._json(200, {"peer_id": peer.peer_id,
                                        "confirmed": True})
            if route.path == "/api/v1/peer/policy":
                from .federation import ACCESS, SCOPES
                peer = service.federation.peers.get(
                    str(body.get("peer_id") or ""))
                if peer is None:
                    return self._json(404, {"error": "no such peer"})
                scope = str(body.get("scope") or peer.scope)
                access = str(body.get("access") or peer.access)
                if scope not in SCOPES or access not in ACCESS:
                    return self._json(400, {
                        "error": "unknown scope or access",
                        "scopes": list(SCOPES), "access": list(ACCESS)})
                lan_url = peer.lan_url
                if body.get("lan_url") is not None:
                    from .federation import ensure_scheme
                    raw_lan = str(body.get("lan_url") or "").strip()
                    lan_url = ensure_scheme(raw_lan) if raw_lan else ""
                    if raw_lan and not lan_url:
                        return self._json(400, {"error": "the home-network address should look "
                                                         "like http://192.168.1.20:6868"})
                peer.scope, peer.access, peer.lan_url = scope, access, lan_url
                if body.get("platforms") is not None:
                    peer.platforms = tuple(body.get("platforms") or ())
                if body.get("libraries") is not None:
                    peer.libraries = tuple(str(name).strip() for name in
                                           (body.get("libraries") or ()) if str(name).strip())
                if body.get("share_emulators") is not None:
                    peer.share_emulators = bool(body.get("share_emulators"))
                if body.get("share_saves") is not None:
                    peer.share_saves = bool(body.get("share_saves"))
                if body.get("sync_saves") is not None:
                    peer.sync_saves = bool(body.get("sync_saves"))
                if body.get("delegate_users") is not None:
                    peer.delegate_users = bool(body.get("delegate_users"))
                service.save_peers()
                service.forget_peer_projection(peer.peer_id)
                return self._json(200, {"peer_id": peer.peer_id,
                                        "scope": peer.scope,
                                        "access": peer.access,
                                        "libraries": list(peer.libraries),
                                        "share_emulators": peer.share_emulators,
                                        "share_saves": peer.share_saves,
                                        "sync_saves": peer.sync_saves,
                                        "lan_url": peer.lan_url})
            if route.path == "/api/v1/peer/netplay":
                # A peer proposing a session. The answer is about bytes.
                peer = service.federation.authenticate(
                    self.headers.get("X-Peer-Id", ""),
                    self.headers.get("X-Peer-Token", ""))
                if peer is None:
                    return self._json(401, {"error": "unknown peer"})
                # Judged against the hash index, not the shelf: a library
                # server's game object has no SHA1, so answering from it
                # could only ever say "missing".
                answer = service.federation.netplay_answer(
                    body.get("offer") or {}, service.hashes.entries())
                if digest := answer.get("their_sha1"):
                    entry = service.hashes.by_sha1(digest)
                    if peer.access != "fetch" or entry is None or not peer.may_see(entry):
                        answer.pop("their_sha1")
                return self._json(200, answer)
            if route.path == "/api/v1/hashes/seed":
                # Netplay from the library server's own hashes, so it works
                # on a shelf too large to audit. Backgrounded: this is
                # minutes of HTTP against a large library.
                return self._json(200, service.start_hash_seed())
            if route.path == "/api/v1/peer/romm":
                # Befriend somebody running a plain RomM. No handshake:
                # there is nobody on the far side who speaks this protocol.
                try:
                    peer = service.federation.add_romm(
                        str(body.get("url") or ""),
                        str(body.get("username") or ""),
                        str(body.get("password") or ""),
                        name=str(body.get("name") or ""),
                        token=str(body.get("token") or ""))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                page = service.friend_shelf(peer.peer_id, limit=1)
                if not page.get("ok"):
                    # Do not keep a friend we could not read: a row that
                    # never works is worse than a clear failure now.
                    service.federation.revoke(peer.peer_id)
                    return self._json(400, {"error": page.get("error", "RomM refused the connection")})
                service.save_peers()
                return self._json(200, {
                    "peer_id": peer.peer_id, "name": peer.name, "titles": page["total"],
                    "detail": f"Connected to {peer.name}: {page['total']} shared title(s)."})
            if route.path == "/api/v1/friends/want":
                # Something off a friend's shelf, into MY wanted list. My
                # indexers fetch it; nothing comes from my friend.
                return self._json(200, service.friend_want(
                    str(body.get("peer_id") or ""),
                    str(body.get("title") or ""),
                    str(body.get("platform") or "")))
            if route.path == "/api/v1/friends/netplay":
                # I offer a friend a game. The offer carries my SHA1.
                return self._json(200, service.netplay_invite(
                    str(body.get("peer_id") or ""),
                    str(body.get("title") or ""),
                    str(body.get("platform") or "")))
            if route.path == "/api/v1/peer/netplay/invite":
                peer, why = service._peer_caller(self.headers)
                if peer is None:
                    return self._json(403, {"ok": False, "error": why})
                try:
                    inv = service.netplay_invites.receive_peer_invite(peer.name, body if isinstance(body, dict) else {})
                    return self._json(200, {"ok": True, "invite": inv})
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
            if route.path.startswith("/api/v1/netplay/public/") and route.path.endswith("/rsvp"):
                token = route.path[len("/api/v1/netplay/public/"):-len("/rsvp")].strip("/")
                try:
                    inv = service.netplay_invites.rsvp(
                        token,
                        player_name=str(body.get("player_name") or ""),
                        status=str(body.get("status") or "going"),
                        note=str(body.get("note") or ""),
                        by_token=True,
                    )
                    return self._json(200, {"ok": True, "invite": inv})
                except KeyError:
                    return self._json(404, {"ok": False, "error": "Invitation not found"})
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
            if route.path == "/api/v1/communities/submit":
                from .netplay_invites import submit_game_community_to_plugin
                hub_home = getattr(service.hub, "home", None) if getattr(service, "hub", None) else None
                res = submit_game_community_to_plugin(
                    hub_home=hub_home,
                    url=str(body.get("url") or ""),
                    name=str(body.get("name") or ""),
                    kind=str(body.get("kind") or "forum"),
                    keywords=str(body.get("keywords") or ""),
                    platform=str(body.get("platform") or ""),
                    description=str(body.get("description") or ""),
                )
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/v1/discords/submit":
                from .netplay_invites import submit_discord_to_plugin
                hub_home = getattr(service.hub, "home", None) if getattr(service, "hub", None) else None
                res = submit_discord_to_plugin(
                    hub_home=hub_home,
                    url=str(body.get("url") or ""),
                    name=str(body.get("name") or ""),
                    keywords=str(body.get("keywords") or ""),
                    platform=str(body.get("platform") or ""),
                    category=str(body.get("category") or "franchise"),
                    description=str(body.get("description") or ""),
                    netplay=bool(body.get("netplay")),
                )
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/v1/netplay/invites":
                host_hdr = self.headers.get("Host") or ""
                proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
                base_url = f"{proto}://{host_hdr}" if host_hdr else ""
                try:
                    game_title = str(body.get("game") or "").strip()
                    plat = str(body.get("platform") or "").strip()
                    sha1 = str(body.get("sha1") or "").strip()
                    if not sha1 and game_title:
                        hx = service.hashes.for_game(game_title, plat)
                        if hx is not None:
                            sha1 = hx.sha1
                    target_peers = body.get("target_peers") or []
                    if not isinstance(target_peers, list):
                        target_peers = []
                    inv = service.netplay_invites.create_invite(
                        game=game_title,
                        session_type=str(body.get("session_type") or "retroarch"),
                        platform=plat,
                        host_name=str(body.get("host_name") or service.federation.name or "Host"),
                        room_code=str(body.get("room_code") or ""),
                        host_address=str(body.get("host_address") or ""),
                        join_url=str(body.get("join_url") or ""),
                        core=str(body.get("core") or ""),
                        sha1=sha1,
                        discord_url=str(body.get("discord_url") or ""),
                        max_players=body.get("max_players", 4),
                        expires_in_hours=body.get("expires_in_hours", 8),
                        scheduled_for=str(body.get("scheduled_for") or ""),
                        target_peers=target_peers,
                        note=str(body.get("note") or ""),
                        base_url=base_url,
                    )
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
                delivered = []
                for pid in target_peers:
                    peer_obj, _ = service._friend(str(pid))
                    if peer_obj is not None and getattr(peer_obj, "kind", "") != "romm":
                        resp_p, _ = service._call_friend(peer_obj, "POST", "/api/v1/peer/netplay/invite", inv)
                        if resp_p and resp_p.get("ok"):
                            delivered.append(peer_obj.name)
                return self._json(200, {"ok": True, "invite": inv, "delivered_to": delivered})
            if route.path.startswith("/api/v1/netplay/invites/") and route.path.endswith("/rsvp"):
                inv_id = route.path[len("/api/v1/netplay/invites/"):-len("/rsvp")].strip("/")
                try:
                    inv = service.netplay_invites.rsvp(
                        inv_id,
                        player_name=str(body.get("player_name") or service.federation.name or "Player"),
                        status=str(body.get("status") or "going"),
                        note=str(body.get("note") or ""),
                    )
                    return self._json(200, {"ok": True, "invite": inv})
                except KeyError:
                    return self._json(404, {"ok": False, "error": "Invitation not found"})
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
            if route.path.startswith("/api/v1/netplay/invites/") and route.path.endswith("/status"):
                inv_id = route.path[len("/api/v1/netplay/invites/"):-len("/status")].strip("/")
                try:
                    inv = service.netplay_invites.update_status(inv_id, str(body.get("status") or ""))
                    return self._json(200, {"ok": True, "invite": inv})
                except KeyError:
                    return self._json(404, {"ok": False, "error": "Invitation not found"})
                except ValueError as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
            if route.path == "/api/v1/friends/fetch":
                return self._json(200, service.friend_fetch(
                    str(body.get("peer_id") or ""),
                    str(body.get("title") or ""),
                    str(body.get("platform") or ""),
                    str(body.get("sha1") or ""), str(body.get("rom_id") or "")))
            if route.path == "/api/v1/friends/sync":
                return self._json(200, service.friend_sync_platform(
                    str(body.get("peer_id") or ""),
                    str(body.get("platform") or ""),
                    dry_run=bool(body.get("dry_run", True)),
                    limit=int(body.get("limit") or 500)))
            if route.path == "/api/v1/friends/transfers/retry":
                return self._json(200, service.friend_transfer_retry(str(body.get("id") or "")))
            if route.path == "/api/v1/friends/emulators/install":
                peer_id = str(body.get("peer_id") or "")
                if body.get("all"):
                    return self._json(200, service.friend_install_emulators(peer_id))
                return self._json(200, service.friend_install_emulator(
                    peer_id, str(body.get("entry") or "")))
            if route.path == "/api/v1/friends/emulators/source":
                if body.get("ready_to_play") is not None:
                    service.store.settings["ready_to_play_after_transfer"] = bool(body.get("ready_to_play"))
                    service.store.save()
                if body.get("peer_id") is None:
                    return self._json(200, {"ok": True, "ready_to_play": service.ready_to_play_enabled()})
                return self._json(200, {**service.set_emulator_source(str(body.get("peer_id") or "")),
                                        "ready_to_play": service.ready_to_play_enabled()})
            if route.path == "/api/v1/saves/settings":
                return self._json(200, service.save_sync_configure(body if isinstance(body, dict) else {}))
            if route.path == "/api/v1/saves/sync":
                return self._json(200, service.save_sync_start())
            if route.path == "/api/v1/saves/restore":
                return self._json(200, service.save_sync_restore(str(body.get("id") or "")))
            if route.path == "/api/v1/peer/emulators-folder":
                return self._json(200, service.set_emulators_share_path(str(body.get("path") or "")))
            if route.path == "/api/v1/peer/bios-folder":
                return self._json(200, service.set_bios_folder(str(body.get("path") or "")))
            if route.path == "/api/v1/friends/transfers/cancel":
                return self._json(200, service.friend_transfers_cancel(
                    str(body.get("id") or ""),
                    cancel_all=bool(body.get("all", False))))
            if route.path == "/api/v1/audit/quarantine/move":
                return self._json(200, service.quarantine_duplicates(
                    str(body.get("platform") or ""),
                    list(body.get("files") or [])))
            if route.path == "/api/v1/audit/renames/preview":
                return self._json(200, service.preview_library_renames(
                    str(body.get("platform") or ""),
                    scope=str(body.get("scope") or ""),
                    offset=max(0, int(body.get("offset") or 0))))
            if route.path == "/api/v1/audit/renames/apply":
                return self._json(200, service.apply_library_renames(
                    str(body.get("platform") or ""),
                    list(body.get("files") or [])))
            if route.path == "/api/v1/audit/renames/rollback":
                return self._json(200, service.rollback_library_renames(
                    str(body.get("manifest_id") or "")))
            if route.path == "/api/v1/audit/restore":
                return self._json(200, service.restore_duplicate(
                    str(body.get("manifest_id") or ""),
                    str(body.get("entry_id") or "")))
            if route.path == "/api/v1/audit":
                return self._json(200, service.audit_library(
                    str(body.get("platform") or "")))
            if route.path == "/api/v1/queue/import-plan":
                return self._json(200, service.queue_import_plan(int(body.get("index", -1)), body))
            if route.path == "/api/v1/queue/action":
                return self._json(200, service.queue_action(
                    int(body.get("index", -1)), str(body.get("action") or "")))
            if route.path == "/api/v1/queue/clear":
                return self._json(200, service.clear_queue(
                    str(body.get("state") or "")))
            if route.path == "/api/v1/game/meta":
                platform = str(body.get("platform") or "")
                game = str(body.get("game") or "")
                if not platform or not game:
                    return self._json(400, {"error": "platform and game are required"})
                try:
                    meta = service.store.set_game_meta(
                        platform, game,
                        status=body.get("status"),
                        rating=body.get("rating"),
                        notes=body.get("notes"),
                        preferred_version=body.get("preferred_version"))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                return self._json(200, meta)
            if route.path == "/api/v1/importlist/reconnect":
                result = service.reconnect_import_list(str(body.get("id") or ""), body.get("credential"))
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/importlist":
                cfg = {k: body.get(k, "") for k in
                       ("id", "name", "type", "platform", "content", "url",
                        "steam_id", "profile", "api_key", "source",
                        "gog_username", "openxbl_key", "npsso", "itchio_key",
                        "epic_code", "ea_token", "battlenet_json",
                        "humble_cookie", "battlenet_cookie", "provider")}
                cfg["enable"] = bool(body.get("enable", True))
                cfg["type"] = str(cfg["type"] or "paste").lower()
                if cfg["type"] not in LIST_TYPES:
                    return self._json(400, {
                        "error": f"unknown list type {cfg['type']!r}",
                        "known": sorted(LIST_TYPES)})
                provider = str(cfg.get("provider") or "")
                cfg["provider"] = provider if cfg["type"] == "paste" and provider in OWNED_PROVIDERS else ""
                # Take the whole document a person pasted, not just the
                # bare value: every token page is JSON and select-all-copy
                # is what actually happens.
                from .connect import extract_value
                for secret in ("npsso", "ea_token", "epic_code",
                               "openxbl_key", "itchio_key", "gog_username"):
                    if cfg.get(secret) and cfg[secret] != "********":
                        cfg[secret] = extract_value(secret, cfg[secret])
                if not cfg.get("id"):
                    cfg.pop("id", None)
                else:
                    # An edit must not wipe the ledger of what this list
                    # already added -- losing it would resurrect every
                    # fulfilled title on the next sync. The same rule keeps
                    # every stored credential when the form sends back its
                    # placeholder.
                    old = service.store.get_item("import_lists", cfg["id"])
                    if old:
                        cfg["added"] = old.get("added") or []
                        for secret in LIST_SECRETS:
                            if cfg.get(secret) in ("********", "", None):
                                cfg[secret] = old.get(secret, "")
                        service._restore_list_sync_fields(cfg, old)
                saved = service.store.put_item("import_lists", cfg)
                saved.pop("added", None)
                saved.pop("owned_snapshot", None)
                for secret in LIST_SECRETS:
                    if saved.get(secret):
                        saved[secret] = "********"
                return self._json(200, saved)
            if route.path in ("/api/v1/lists/device", "/api/v1/launchers/connect"):
                try:
                    if route.path == "/api/v1/lists/device":
                        return self._json(200, service.save_device_library(body))
                    return self._json(200, service.connect_launchers(
                        str(body.get("name") or "Local launchers"),
                        str(body.get("platform") or ""), report=body.get("report") is True))
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
                except OverflowError as err:
                    return self._json(409, {"error": str(err)})
                except OSError:
                    return self._json(500, {"error": "Could not save the device report"})
            if route.path == "/api/v1/importlist/preview":
                from .lists import fetch_entries as _fetch_entries
                preview_cfg = {k: body.get(k) or ""
                               for k in ("type", "content", "url", "steam_id",
                                         "profile", "api_key", "source",
                                         "gog_username", "openxbl_key",
                                         "npsso", "itchio_key", "epic_code",
                                         "ea_token", "battlenet_json",
                                         "humble_cookie")}
                preview_cfg["type"] = preview_cfg["type"] or "paste"
                if body.get("id"):
                    stored = service.store.get_item("import_lists",
                                                    str(body["id"])) or {}
                    for secret in LIST_SECRETS:
                        if preview_cfg.get(secret) == "********":
                            preview_cfg[secret] = stored.get(secret, "")
                try:
                    entries = _fetch_entries(preview_cfg)
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                except Exception as exc:
                    return self._json(502, {
                        "error": f"could not fetch the list: {exc.__class__.__name__}"})
                default = str(body.get("platform") or "")
                out = []
                for entry in entries[:500]:
                    platform = resolve(entry.platform or default)
                    out.append({"game": entry.game,
                                "platform": platform.slug if platform else "",
                                "unresolved": platform is None})
                return self._json(200, {"items": out, "total": len(entries)})
            if route.path == "/api/v1/switch/ignore":
                try:
                    return self._json(200, service.switch_ignore(body))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/switch/dbi/start":
                try:
                    return self._json(200, service.dbi_start(body))
                except PermissionError as exc:
                    return self._json(403, {"error": str(exc)})
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/switch/dbi/stop":
                return self._json(200, service.dbi_stop())
            if route.path in ("/api/v1/switch/package", "/api/v1/switch/package/run"):
                try:
                    if route.path == "/api/v1/switch/package":
                        return self._json(200, service.switch_package_info(body))
                    return self._json(202, service.switch_package_run(body))
                except PermissionError as exc:
                    return self._json(403, {"error": str(exc)})
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path == "/api/v1/switch/nsz/convert":
                try:
                    return self._json(202, service.switch_nsz_convert(body))
                except PermissionError as exc:
                    return self._json(403, {"error": str(exc)})
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
            if route.path in ("/api/v1/file-reports/submit", "/api/v1/file-reports/quarantine",
                              "/api/v1/file-reports/restore", "/api/v1/support/github"):
                if not isinstance(body, dict):
                    return self._json(400, {"error": "Use a JSON object"})
                reports = service.report_manager()
                try:
                    if route.path == "/api/v1/file-reports/submit":
                        result = reports.submit(body.get("file"), body.get("category"), body.get("notes", ""))
                    elif route.path == "/api/v1/file-reports/quarantine":
                        result = reports.quarantine(body.get("id"))
                    elif route.path == "/api/v1/file-reports/restore":
                        result = reports.restore(body.get("id"))
                    else:
                        result = reports.github(body.get("title"), body.get("body"),
                            confirm=body.get("confirm") is True, report_id=body.get("report_id", ""),
                            kind=body.get("kind", ""))
                    return self._json(200, result)
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                except OSError:
                    return self._json(400, {"error": "File unavailable or operation not permitted; no existing destination was overwritten"})
            if route.path == "/api/v1/setup/complete":
                return self._json(200, service.finish_setup_guide(
                    str(body.get("mode") or "organize")))
            if route.path == "/api/v1/setup/dats":
                result = service.setup_dats(str(body.get("directory") or ""))
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/setup":
                # First-run claim. Open only while unclaimed, and it closes the
                # moment it succeeds -- so this is a one-shot, not a standing
                # unauthenticated way to reset the password.
                already_claimed = {
                    "error": "already set up",
                    "detail": "This ROMarr already has a password. Sign in "
                              "instead.",
                }
                if service.claimed:
                    return self._json(409, already_claimed)
                if not isinstance(body, dict):
                    return self._json(400, {"error": "Use a JSON object"})
                password = str(body.get("password") or "")
                if len(password) < MIN_PASSWORD:
                    return self._json(400, {
                        "error": "weak password",
                        "detail": f"Use at least {MIN_PASSWORD} characters.",
                    })
                try:
                    token = service.claim_setup(password)
                except Exception:
                    log.exception("failed to persist initial setup password")
                    return self._json(500, {
                        "error": "could not save password",
                        "detail": "Could not persist the setup password.",
                    })
                if token is None:
                    return self._json(409, already_claimed)
                return self._send_session(token, {"ok": True})
            if route.path == "/api/v1/login":
                # Exchange a credential for a session, so a browser presents
                # the key once instead of carrying it in every request and
                # holding it in the page where any script can read it.
                supplied = str(body.get("apikey") or "")
                password = str(body.get("password") or "")
                if not (service.auth.check_key(supplied)
                        or service.auth.check_password(password)):
                    return self._json(401, {"error": "unauthorised"})
                # The second factor gates the session, not the API key: a key
                # is already a high-entropy secret and a script cannot be
                # prompted. What 2FA protects is the interactive login.
                if service.auth.totp.enabled and not supplied:
                    if not service.auth.totp.verify(body.get("totp")):
                        return self._json(401, {"error": "unauthorised",
                                                "detail": "two-factor code "
                                                          "required or wrong"})
                token = service.auth.issue_session()
                return self._send_session(token, {"ok": True})
            if route.path == "/api/v1/connection/test" and body.get("type"):
                # The editor's Test button posts the form it is showing, which
                # may not be saved yet. Answer for that connection -- not for
                # whatever happens to be stored -- or a brand-new webhook can
                # never be tested before it is saved.
                spec = NOTIFIERS.get(str(body.get("type")).lower())
                if spec is None:
                    return self._json(200, {"ok": False,
                                            "message": "unknown connection type"})
                cfg = dict(body)
                if cfg.get("id"):
                    old_cfg = service.store.get_item("connections",
                                                     str(cfg["id"])) or {}
                    # `secret` too: the GET masks a webhook's signing secret,
                    # and a test signed with the placeholder fails verification.
                    for key in ("url", "token", "password", "key", "secret"):
                        if cfg.get(key, "") in ("********", ""):
                            cfg[key] = old_cfg.get(key, "")
                ok, detail = send_test(cfg)
                return self._json(200, {"ok": ok, "message": detail})
            if route.path == "/api/v1/connection/test":
                got = service.notify(Message(
                    "grab", "ROMarr test notification",
                    body="If you can read this, the connection works.",
                    reasons=("+50 this is a test",)))
                return self._json(200, {"results": got})
            if route.path == "/api/v1/tag":
                merged = service.tag(str(body.get("id") or ""),
                                     add=body.get("add"),
                                     remove=body.get("remove"))
                return self._json(200, {"tags": merged})
            if route.path == "/api/v1/hub/catalog/preset":
                raw_presets = body.get("presets") if isinstance(body, dict) else None
                if raw_presets is None and isinstance(body, dict) and body.get("preset"):
                    raw_presets = [body.get("preset")]
                if not isinstance(raw_presets, list):
                    return self._json(400, {"ok": False, "error": "presets must be a list of forge preset names"})
                res = hub.connect_forge_presets(raw_presets)
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/v1/hub/starter-pack":
                res = hub.install_starter_pack()
                return self._json(200 if res.get("ok") else 500, res)
            if route.path == "/api/v1/hub/submit":
                # Prepared, never sent. Publishing under somebody's name is
                # their decision; a tool that posts because a button was
                # clicked in a settings page has made it for them.
                submission = Submission(
                    slug=str(body.get("slug") or "").strip(),
                    name=str(body.get("name") or "").strip(),
                    repository=str(body.get("repository") or "").strip(),
                    author=str(body.get("author") or "").strip(),
                    description=str(body.get("description") or "").strip(),
                    capabilities=list(body.get("capabilities") or []),
                    platforms=list(body.get("platforms") or []),
                )
                problems = submission.problems(
                    service.store.settings.get("plugin_hosts") or None)
                if problems:
                    return self._json(400, {"problems": problems})
                return self._json(200, {
                    "entry": submission.as_entry(),
                    "submit_url": submission_link(submission),
                    "note": "ROMarr does not post this for you. Open the link "
                            "to review and submit it yourself.",
                })
            if route.path == "/api/v1/hub/source/install":
                return self._install_hub_source(str(body.get("url") or ""))
            if route.path == "/api/v1/hub/source/check":
                got = check_source(
                    str(body.get("url") or ""),
                    service.store.settings.get("plugin_hosts") or None)
                return self._json(200 if got.ok else 400, {
                    "ok": got.ok, "url": got.url, "host": got.host,
                    "reason": got.reason,
                })
            if route.path == "/api/v1/conversion/preview":
                return self._json(*conversion_api.preview(service, body))
            if route.path == "/api/v1/conversion/run":
                return self._json(*conversion_api.run(service, body))
            if route.path == "/api/v1/conversion/cleanup":
                return self._json(*conversion_api.cleanup(service, body))
            if route.path == "/api/v1/hub/compressatorium":
                from . import compressatorium_plugin
                payload = body if isinstance(body, dict) else {}
                url = payload.get("url")
                api_key = payload.get("api_key")
                if (url is not None and not isinstance(url, str)) or \
                        (api_key is not None and not isinstance(api_key, str)):
                    return self._json(400, {"ok": False,
                                            "error": "url and api_key must be strings"})
                result = compressatorium_plugin.configure(
                    url=url, api_key=api_key,
                    clear_api_key=payload.get("clear_api_key") is True)
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/hub/mdm":
                from . import mdm_plugin
                payload = body if isinstance(body, dict) else {}
                fields = {k: payload.get(k)
                          for k in ("mode", "remote_url", "api_token", "category")}
                if any(v is not None and not isinstance(v, str) for v in fields.values()):
                    return self._json(400, {"ok": False, "error": (
                        "mode, remote_url, api_token and category must be strings")})
                conns = payload.get("connections")
                if conns is not None and (isinstance(conns, bool)
                                          or not isinstance(conns, (int, str))):
                    return self._json(400, {"ok": False,
                                            "error": "connections must be a number"})
                result = mdm_plugin.configure(
                    **fields, connections=conns,
                    clear_api_token=payload.get("clear_api_token") is True)
                if result.get("ok"):
                    service.reload_clients()
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/arcade-punks/grab":
                payload = body if isinstance(body, dict) else {}
                fields = {k: payload.get(k, "") for k in ("url", "game", "platform")}
                if any(not isinstance(v, str) for v in fields.values()):
                    return self._json(400, {"ok": False,
                                            "error": "url, game and platform must be strings"})
                result = service.grab_arcade_punks(
                    fields["url"], game=fields["game"], platform_slug=fields["platform"])
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/hub/archive-org/auth":
                payload = body if isinstance(body, dict) else {}
                result = hub.archive_org_auth_configure(
                    email=payload.get("email", ""), password=payload.get("password", ""),
                    clear=payload.get("clear", False))
                return self._json(200 if result.get("ok") else 400, result)
            if route.path in ("/api/v1/hub/plugin/config", "/api/v1/hub/plugin/run",
                              "/api/v1/hub/plugin/sync-start"):
                payload = body if isinstance(body, dict) else {}
                slug = str(payload.get("slug") or "").strip()
                if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
                    return self._json(400, {"error": "a plugin slug is required"})
                if route.path == "/api/v1/hub/plugin/config":
                    values, secrets_in = payload.get("values") or {}, payload.get("secrets") or {}
                    clear = payload.get("clear") or []
                    if not (isinstance(values, dict) and isinstance(secrets_in, dict)
                            and isinstance(clear, list)):
                        return self._json(400, {"error": "values and secrets are objects, clear a list"})
                    result = plugin_dashboard.save(slug, values, secrets_in, clear)
                elif route.path == "/api/v1/hub/plugin/sync-start":
                    result = plugin_dashboard.start_sync(slug)
                else:
                    result = plugin_dashboard.run(
                        slug, str(payload.get("action") or ""),
                        query=str(payload.get("query") or ""),
                        platform=str(payload.get("platform") or ""),
                        rom_id=str(payload.get("rom_id") or ""),
                        source_id=str(payload.get("source_id") or ""))
                return self._json(200 if result.get("ok") else 400, result)
            if route.path == "/api/v1/hub/plugin":
                slug = (body.get("slug") or "").strip()
                action = (body.get("action") or "").strip()
                if not slug or action not in ("install", "enable", "disable", "uninstall", "repair"):
                    return self._json(400, {"error": "slug and a valid action are required"})
                if action == "install" and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
                    return self._install_hub_source(slug)
                if action == "repair":
                    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug):
                        return self._json(400, {"error": "a plugin slug is required"})
                    result = hub.repair_plugin(slug)
                    return self._json(200 if result["ok"] else 400, result)
                fn = {"install": hub.install, "enable": hub.enable,
                      "disable": plugin_dashboard.disable, "uninstall": hub.uninstall}[action]
                result = fn(slug)
                return self._json(200 if result.get("ok") else 500, result)
            if route.path == "/api/v1/hub/igir":
                cfg = hub.igir_profile_from_settings(service.store.settings)
                if isinstance(body, dict):
                    cfg.update({k: v for k, v in body.items() if v is not None})
                res = hub.run_igir(cfg)
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/v1/hub/exo2romm":
                res = hub.run_exo2romm(body if isinstance(body, dict) else {},
                                       allowed_roots=service.exo2romm_roots())
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/v1/hub/fleet":
                res = hub.build_fleet_sync_plan(body if isinstance(body, dict) else {})
                return self._json(200 if res.get("ok") else 400, res)
            if route.path == "/api/request":
                game = (body.get("game") or "").strip()
                platform = (body.get("platform") or "").strip()
                if not game or not platform:
                    return self._json(400, {"error": "game and platform are required"})
                if "parts" in body and not isinstance(body["parts"], list):
                    return self._json(400, {"error": "parts must be a list"})
                return self._json(200, service.request(game, platform, parts=body.get("parts")))
            # Integration API: the request asset API external platforms poll.
            # POST: accept a request from an external game platform and start
            # the same search + grab pipeline the native button uses.
            # The response carries a stable request id the caller tracks.
            # GET: poll status -- requested, searching, download, imported,
            # available. Assets list the imported file paths for the player.
            if route.path == "/api/v1/integration/requests":
                game = (body.get("name") or "").strip()
                platform = (body.get("platform") or "").strip()
                if not game or not platform:
                    return self._json(400, {"error": "name and platform are required"})
                # The peer's own id, when it sends one, makes a retried POST
                # the same request rather than a second download.
                ext_id = (str(body.get("externalRequestId") or "").strip()
                          or uuid.uuid4().hex[:16])
                if len(ext_id) > 64:
                    # Truncating would fold two ids into one request.
                    return self._json(400, {"error": "externalRequestId is longer than 64 characters"})
                # The claim is atomic: two concurrent POSTs with one id must
                # not both reach a download client.
                if service.store.claim_seerr_request(SeerrRequest(
                        ext_id, platform, game=game, name=game, status="searching")):
                    result = service.request(game, platform,
                                             external_request_id=ext_id)
                    row = service.store.get_seerr_request(ext_id)
                    if not result.get("ok") and row.status == "searching":
                        # Some failures (an unknown platform) return before
                        # the pipeline touches the row; none may leave it
                        # "searching" forever.
                        service.store.update_seerr_request(
                            ext_id, status="failed",
                            error=str(result.get("error") or ""),
                            only_if_not_cancelled=True)
                return self._json(202, integration_view(
                    service.store.get_seerr_request(ext_id)))
            if route.path == "/api/v1/wanted/add":
                game = str(body.get("game") or "").strip()
                platform = str(body.get("platform") or "").strip()
                if not game or not platform:
                    return self._json(400, {"error": "game and platform are required"})
                if any(k in body and not isinstance(body[k], bool) for k in ("monitored", "search")):
                    return self._json(400, {"error": "monitored and search must be booleans"})
                if len(game) > 200:
                    return self._json(400, {"error": "game must be at most 200 characters"})
                if "parts" in body and not isinstance(body["parts"], list):
                    return self._json(400, {"error": "parts must be a list"})
                return self._json(200, service.add_wanted(
                    game, platform, monitored=bool(body.get("monitored", True)),
                    search=bool(body.get("search")), parts=body.get("parts")))
            if route.path == "/api/v1/wanted/preferred-group":
                game = str(body.get("game") or "").strip()
                platform = resolve(str(body.get("platform") or ""))
                if not game or platform is None:
                    return self._json(400, {"error": "game and platform are required"})
                try:
                    group = clean_group_name(body.get("group"))
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
                ok = service.store.set_preferred_group(game, platform.slug, group)
                return self._json(200 if ok else 404, {"ok": ok, "preferred_group": group})
            if route.path == "/api/v1/wanted/monitor":
                game = str(body.get("game") or "").strip()
                platform = resolve(str(body.get("platform") or ""))
                if not game or platform is None:
                    return self._json(400, {"error": "game and platform are required"})
                if "monitored" in body and not isinstance(body["monitored"], bool):
                    return self._json(400, {"error": "monitored must be a boolean"})
                ok = service.store.set_monitored(game, platform.slug,
                                                 bool(body.get("monitored", True)))
                return self._json(200 if ok else 404, {"ok": ok})
            if route.path == "/api/v1/release/grab":
                release_id = (body.get("id") or "").strip()
                if not release_id:
                    return self._json(400, {"error": "id is required"})
                platform_name = str(body.get("platform") or "").strip()
                return self._json(
                    200, service.grab_candidate(release_id, platform_name))
            if route.path == "/api/import":
                return self._json(200, {"imported": service.import_finished()})
            if route.path in ("/api/v1/downloadclient", "/api/v1/indexer"):
                is_indexer = "indexer" in route.path
                key = "indexers" if is_indexer else "download_clients"
                with service._metadata_lock:
                    existing = service.store.get_item(key, body.get("id")) if body.get("id") else None
                    if (not is_indexer
                            and str(body.get("type") or "").lower() in ("hub", "direct")
                            and str((existing or {}).get("type") or "").lower() != str(body.get("type") or "").lower()
                            and any(str(row.get("type") or "").lower() == str(body.get("type") or "").lower()
                                    for row in service.store.list_items(key))):
                        label = "ROM Hub" if str(body.get("type") or "").lower() == "hub" else "Direct HTTP"
                        return self._json(409, {
                            "error": f"{label} is already set up. Edit its existing download client."
                        })
                    # Each family merges against its OWN type specs: the
                    # downloaders merge looks secrets up in CLIENT_TYPES, which
                    # has no entry for "prowlarr" -- it silently merged nothing
                    # and stored the form's `********` placeholder as the real
                    # API key (#57). Same split for redaction on the way out.
                    merged = (merge_indexer_secrets(dict(body), existing)
                              if is_indexer
                              else merge_secrets(dict(body), existing))
                    if is_indexer:
                        try:
                            merged["timeout"] = indexer_timeout(merged)
                            if str(merged.get("type") or "").lower() == "prowlarr":
                                parse_prowlarr_indexer_ids(merged.get("indexer_ids"))
                        except ValueError as err:
                            return self._json(400, {"error": str(err)})
                    else:
                        # While the MDM plugin is set it is where these
                        # settings live, so the edit goes there too. The
                        # plugin is written first: if it refuses, the row
                        # is not saved either, and the two never disagree.
                        from . import mdm_plugin
                        synced = mdm_plugin.sync_from_client(dict(body))
                        if not synced.get("ok"):
                            return self._json(400, {"error": synced.get("error")
                                                    or "could not save the MDM plugin settings"})
                    saved = service.store.put_item(key, merged)
                    service.reload_clients()
                return self._json(200, redact_indexer(saved) if is_indexer
                                  else redact(saved))
            if route.path == "/api/v1/library":
                with service._metadata_lock:
                    existing = (service.store.get_item("libraries", body.get("id"))
                                if body.get("id") else None)
                    incoming = merge_library_secrets(dict(body), existing)
                    # Exactly one default. Marking a second would make routing
                    # depend on stored order, which is not something anybody can
                    # see, let alone reason about.
                    if incoming.get("is_default"):
                        for other in service.store.list_items("libraries"):
                            if other.get("id") != incoming.get("id") and other.get("is_default"):
                                other["is_default"] = False
                                service.store.put_item("libraries", other)
                    saved = service.store.put_item("libraries", incoming)
                    service.reload_libraries()
                return self._json(200, redact_library(saved))
            if route.path == "/api/v1/library/scrape":
                library_id = str(body.get("library") or "")
                options = {"platform": str(body.get("platform") or ""),
                           "style": str(body.get("style") or "")}
                try:
                    if body.get("apply"):
                        return self._json(200, service.scrape_library_start(
                            library_id, limit=int(body.get("limit") or 0), **options))
                    return self._json(200, service.scrape_library_preview(library_id, **options))
                except (TypeError, ValueError) as err:
                    return self._json(400, {"error": str(err)})
                except RuntimeError as err:
                    return self._json(409, {"error": str(err)})
            if route.path == "/api/v1/library/test":
                existing = (service.store.get_item("libraries", body.get("id"))
                            if body.get("id") else None)
                return self._json(200, service.test_library(
                    merge_library_secrets(dict(body), existing)))
            if route.path == "/api/v1/backlog":
                try:
                    entry = service.backlog_store().upsert(
                        game_key=str(body.get("game_key") or ""),
                        title=(str(body["title"]) if "title" in body and body["title"] is not None else None),
                        platform=(str(body["platform"]) if "platform" in body and body["platform"] is not None else None),
                        status=str(body.get("status") or "unplayed"),
                        rating=body["rating"] if "rating" in body else None,
                        notes=body["notes"] if "notes" in body else None,
                    )
                    return self._json(200, {"ok": True, "item": entry.to_dict()})
                except ValueError as err:
                    return self._json(400, {"ok": False, "error": str(err)})
            if route.path == "/api/v1/lancache/prefill":
                dry_run = bool(body.get("dry_run")) if isinstance(body, dict) else False
                provider = str(body.get("provider") or "steam") if isinstance(body, dict) else "steam"
                try:
                    return self._json(200, service.start_lancache_prefill(dry_run=dry_run, provider=provider))
                except ValueError as err:
                    return self._json(400, {"ok": False, "error": str(err)})
                except RuntimeError as err:
                    return self._json(409, {"ok": False, "error": str(err)})
            if route.path in ("/api/v1/backlog/journal", "/api/v1/backlog/journal/delete",
                              "/api/v1/backlog/screenshot", "/api/v1/backlog/screenshot/delete"):
                if not isinstance(body, dict):
                    return self._json(400, {"error": "expected a JSON object"})
                journal = service.play_journal()
                ident = {"game_key": str(body.get("game_key") or ""),
                         "title": str(body.get("title") or ""),
                         "platform": str(body.get("platform") or "")}
                try:
                    if route.path == "/api/v1/backlog/journal":
                        return self._json(200, {"ok": True, "item": journal.add_entry(
                            **ident, played_on=body.get("played_on"),
                            minutes=body.get("minutes"), note=str(body.get("note") or ""))})
                    if route.path == "/api/v1/backlog/screenshot":
                        try:
                            data = base64.b64decode(str(body.get("data") or ""), validate=True)
                        except (ValueError, binascii.Error):
                            return self._json(400, {"ok": False, "error": "data must be base64"})
                        return self._json(200, {"ok": True, "item": journal.add_screenshot(
                            data=data, caption=str(body.get("caption") or ""), **ident)})
                    remove = (journal.delete_entry if route.path.endswith("journal/delete")
                              else journal.delete_screenshot)
                    ok = remove(int(body.get("id")))
                    return self._json(200 if ok else 404, {"ok": ok})
                except (TypeError, ValueError) as err:
                    return self._json(400, {"ok": False, "error": str(err)})
            if route.path == "/api/v1/moonlight/pin":
                return self._json(200, service.moonlight_pin(body))
            if route.path == "/api/v1/downloadclient/test":
                # Tested against the submitted form, with any untouched secret
                # filled back in, so Test reflects what Save would store.
                existing = service.store.get_item("download_clients", body.get("id"))                     if body.get("id") else None
                from . import mdm_plugin
                return self._json(200, service.test_client(
                    mdm_plugin.for_test(body, merge_secrets(dict(body), existing)),
                    use_plugin=False))
            if route.path in ("/api/v1/emulators/cores/install", "/api/v1/emulators/cores/configure"):
                try:
                    core_hub = CoreHub(service.store.path.parent)
                    result = (core_hub.configure() if route.path.endswith("/configure") else
                              core_hub.install(str(body.get("id") or ""), scanner=service.scan_installation))
                    return self._json(200, result)
                except (ValueError, OSError, requests.RequestException, scanners.ScanUnavailable) as err:
                    log.warning("Core installation failed: %s", type(err).__name__)
                    return self._json(400, {"error": str(err) if isinstance(err, (ValueError, scanners.ScanUnavailable))
                                           else "Could not install this core"})
            if route.path == "/api/v1/emulators/auto-install":
                try:
                    from . import runtime_setup as _rs
                    mgr = service.runtime_manager()
                    slug = str(body.get("id") or "").strip().lower()
                    if not slug:
                        raise ValueError("Emulator id is required")
                    result = mgr._install_emulator_latest(slug, scanner=service.scan_installation)
                    return self._json(200, result)
                except (ValueError, OSError, RuntimeError, requests.RequestException, scanners.ScanUnavailable) as err:
                    log.warning("Emulator auto-install failed: %s", type(err).__name__)
                    return self._json(400, {"error": str(err) if isinstance(err, (ValueError, RuntimeError, scanners.ScanUnavailable)) else "Emulator auto-install failed"})
            if route.path == "/api/v1/emulators/install":
                try:
                    emulator_hub = EmulatorHub(service.store.path.parent)
                    result = emulator_hub.install(str(body.get("id") or ""),
                                         str(body.get("asset") or ""),
                                         str(body.get("sha256") or ""),
                                         scanner=service.scan_installation)
                    return self._json(200, result)
                except (ValueError, OSError, requests.RequestException,
                        scanners.ScanUnavailable) as err:
                    log.warning("Emulator installation failed: %s", type(err).__name__)
                    return self._json(400, {"error": str(err) if isinstance(err, (ValueError, scanners.ScanUnavailable)) else "Emulator installation failed"})
            if route.path == "/api/v1/cartridge/install":
                try:
                    cartridge_hub = CartridgeHub(service.store.path.parent)
                    if not cartridge_hub.status()["can_auto_install"]:
                        return self._json(400, {"error": "Install Cartridge on a Windows device."})
                    result = cartridge_hub.install(scanner=service.scan_installation)
                    return self._json(200, result)
                except (ValueError, OSError, requests.RequestException, scanners.ScanUnavailable) as err:
                    log.warning("Cartridge installation failed: %s", type(err).__name__)
                    return self._json(400, {"error": str(err) if isinstance(err, (ValueError, scanners.ScanUnavailable)) else "Cartridge installation failed"})
            if route.path == "/api/v1/cartridge/launch":
                try:
                    cartridge_hub = CartridgeHub(service.store.path.parent)
                    port_val = service.port if hasattr(service, "port") else 6868
                    result = cartridge_hub.launch(port=port_val, game_id=str(body.get("game_id") or "") or None)
                    return self._json(200, result)
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/systems/setup":
                try:
                    from . import runtime_setup as _rs
                    mgr = service.runtime_manager()
                    prefer = body.get("prefer_standalone")
                    result = mgr.setup_system(
                        str(body.get("platform") or ""),
                        quality=str(body.get("quality") or "recommended"),
                        prefer_standalone=bool(prefer) if prefer is not None else None,
                        emulator_override=(str(body.get("emulator") or "").strip() or None),
                        install_binary=body.get("install_binary", True) is not False,
                        install_core=body.get("install_core", True) is not False,
                        fullscreen=bool(body.get("fullscreen", False)),
                        scanner=service.scan_installation,
                    )
                    return self._json(200, result)
                except (ValueError, OSError, requests.RequestException, scanners.ScanUnavailable) as err:
                    log.warning("System setup failed: %s", type(err).__name__)
                    return self._json(400, {"error": str(err) if isinstance(err, (ValueError, scanners.ScanUnavailable)) else "System setup failed"})
            if route.path == "/api/v1/systems/directories":
                try:
                    from . import presets as _presets
                    return self._json(200, {"ok": True, "directories": _presets.save_directories(service.store.path.parent, dict(body))})
                except (ValueError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/systems/autofind":
                try:
                    from . import runtime_setup as _rs
                    mgr = service.runtime_manager()
                    extra = body.get("folders") if isinstance(body.get("folders"), list) else []
                    return self._json(200, mgr.auto_find(extra_folders=[str(x) for x in extra]))
                except (ValueError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/systems/preset":
                try:
                    from . import presets as _presets
                    result = _presets.apply_preset(
                        service.store.path.parent,
                        str(body.get("platform") or ""),
                        quality=str(body.get("quality") or "recommended"),
                        emulator_override=(str(body.get("emulator") or "").strip() or None),
                        fullscreen=bool(body.get("fullscreen", False)),
                    )
                    return self._json(200, result)
                except (ValueError, OSError) as err:
                    return self._json(400, {"error": str(err) if isinstance(err, ValueError) else "Could not apply preset"})
            if route.path == "/api/v1/systems/launch":
                try:
                    from . import runtime_setup as _rs
                    mgr = service.runtime_manager()
                    prefer = body.get("prefer_standalone")
                    fs = body.get("fullscreen")
                    from . import discord_presence
                    launch_platform = str(body.get("platform") or "")
                    launch_rom = str(body.get("rom_path") or "")
                    result = mgr.launch_game(
                        launch_platform,
                        launch_rom,
                        prefer_standalone=bool(prefer) if prefer is not None else None,
                        fullscreen=bool(fs) if fs is not None else None,
                        dry_run=bool(body.get("dry_run", False)),
                        allowed_roots=[service.store.path.parent],
                        on_launch=lambda proc: discord_presence.on_launch(
                            service.store.settings, Path(launch_rom).stem,
                            getattr(resolve(launch_platform), "name", launch_platform), proc),
                    )
                    return self._json(200, result)
                except (ValueError, FileNotFoundError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/auth":
                try:
                    from .storefronts import StorefrontManager
                    mgr = StorefrontManager(service.store.path.parent)
                    result = mgr.authenticate(str(body.get("store") or ""), dict(body))
                    return self._json(200, result)
                except (ValueError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/logout":
                try:
                    from .storefronts import StorefrontManager
                    mgr = StorefrontManager(service.store.path.parent)
                    return self._json(200, mgr.logout(str(body.get("store") or "")))
                except ValueError as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/install":
                try:
                    from .storefronts import StorefrontManager
                    mgr = StorefrontManager(service.store.path.parent)
                    result = mgr.install_game(
                        str(body.get("store") or ""),
                        str(body.get("app_id") or ""),
                        install_dir=body.get("install_dir"),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    return self._json(200, result)
                except (ValueError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/storefronts/launch":
                try:
                    from .storefronts import StorefrontManager
                    mgr = StorefrontManager(service.store.path.parent)
                    result = mgr.launch_game(
                        str(body.get("store") or ""),
                        str(body.get("app_id") or ""),
                        wine_prefix=body.get("wine_prefix"),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    return self._json(200, result)
                except (ValueError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/agent/execute":
                try:
                    from .local_agent import LocalAgent
                    agent = LocalAgent(service.store.path.parent)
                    result = agent.execute_action(str(body.get("action") or ""), body.get("payload") or {})
                    return self._json(200, result)
                except (ValueError, FileNotFoundError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/backends/wine/prefix":
                try:
                    from .backends import WineProtonRunner
                    runner = WineProtonRunner(service.store.path.parent)
                    result = runner.create_prefix(
                        str(body.get("name") or ""),
                        recipe=str(body.get("recipe") or "generic"),
                        proton_path=str(body.get("proton_path") or ""),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    return self._json(200, result)
                except (ValueError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/backends/wine/launch":
                try:
                    from .backends import WineProtonRunner
                    runner = WineProtonRunner(service.store.path.parent)
                    result = runner.launch_windows_exe(
                        str(body.get("prefix") or ""),
                        str(body.get("exe_path") or ""),
                        args=list(body.get("args") or []),
                        use_umu=body.get("use_umu", True) is not False,
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    return self._json(200, result)
                except (ValueError, FileNotFoundError, RuntimeError, OSError) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/backends/proxmox/vm":
                try:
                    from .backends import ProxmoxVMController
                    ctrl = ProxmoxVMController(
                        str(body.get("host") or ""),
                        str(body.get("token_id") or ""),
                        str(body.get("token_secret") or ""),
                        port=int(body.get("port") or 8006),
                        verify_ssl=bool(body.get("verify_ssl", False)),
                    )
                    op = str(body.get("action") or "list").strip().lower()
                    node = str(body.get("node") or "").strip()
                    if op == "nodes":
                        result = {"ok": True, "nodes": ctrl.list_nodes()}
                    elif op == "list":
                        result = {"ok": True, "vms": ctrl.list_vms(node)}
                    elif op == "status":
                        result = {"ok": True, "vm": ctrl.vm_status(node, int(body["vmid"]))}
                    elif op == "start":
                        result = ctrl.start_vm(node, int(body["vmid"]))
                    elif op == "stop":
                        result = ctrl.stop_vm(node, int(body["vmid"]), graceful=body.get("graceful", True) is not False)
                    elif op == "clone":
                        result = ctrl.clone_gaming_vm(
                            node, int(body["template_vmid"]), int(body["new_vmid"]), str(body.get("name") or ""),
                            full=bool(body.get("full", False)),
                        )
                    else:
                        raise ValueError(f"Unsupported Proxmox action: {op}")
                    return self._json(200, result)
                except (ValueError, KeyError, requests.RequestException) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/emulators/plug-and-play":
                try:
                    cartridge_hub = CartridgeHub(service.store.path.parent)
                    result = cartridge_hub.plug_and_play_setup()
                    return self._json(200, result)
                except Exception as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/security/inspect":
                try:
                    return self._json(200, service.security_inspect(
                        str(body.get("path") or ""), str(body.get("engine") or "")))
                except (ValueError, OSError, scanners.ScanUnavailable) as err:
                    return self._json(400, {"error": str(err)})
            if route.path == "/api/v1/downloadclient/mdm/install":
                try:
                    return self._json(200, service.mdm_install(body.get("version", "")))
                except (mdm.MdmError, OSError, ValueError) as err:
                    return self._json(400, {"ok": False, "error": str(err)})
            if route.path == "/api/v1/indexer/test":
                # merge_indexer_secrets: a Test pressed on a saved indexer
                # whose form still shows `********` must test the STORED key,
                # not eight asterisks (#57: "Rejected the API key" after save).
                existing = service.store.get_item("indexers", body.get("id"))                     if body.get("id") else None
                return self._json(200, service.test_indexer(
                    merge_indexer_secrets(dict(body), existing)))
            if route.path in ("/api/v1/webhook", "/api/v1/webhook/ggrequestz"):
                result = service.handle_request_webhook(body)
                # GG Requestz treats every 2xx response as delivered and does
                # not inspect the JSON body. Returning 200 with {ok:false}
                # therefore made an unmapped platform disappear silently.
                # 202 is truthful for the asynchronous happy path; 422 makes
                # the sender log a rejected event and gives the operator a
                # reason in our response and logs.
                return self._json(202 if result.get("ok") else 422, result)
            if route.path == "/api/v1/health/fix":
                if not isinstance(body, dict):
                    return self._json(400, {"error": "a JSON object is required"})
                fix_id = str(body.get("id") or "").strip()
                if not fix_id:
                    return self._json(400, {"error": "id is required"})
                result = health.apply_fix(
                    service, fix_id, confirm=body.get("confirm") is True)
                return self._json(200 if result.get("ok") else 409, result)
            if route.path == "/api/v1/command":
                name = (body.get("name") or "").strip()
                if not name:
                    return self._json(400, {"error": "name is required"})
                # The Decompress command takes options in the body: which
                # directory, whether to delete originals after verification,
                # and whether this is a dry run. ApplyUpdate can pin the
                # displayed candidate.
                if name == "Decompress":
                    return self._json(200, service.decompress_batch(
                        str(body.get("directory") or ""),
                        delete_originals=bool(body.get("delete_originals")),
                        dry_run=bool(body.get("dry_run"))))
                if name == "UpdateCheck" and "request_id" in body:
                    request_id = body["request_id"]
                    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
                        return self._json(400, {"error": "Invalid update check request ID"})
                    return self._json(200, service.check_update(manual=True, request_id=request_id))
                if name == "ApplyPluginUpdates":
                    request_id, offers = body.get("request_id"), body.get("target")
                    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
                        return self._json(400, {"error": "Invalid plugin update request ID"})
                    if (not isinstance(offers, dict) or not offers
                            or any(not name or not isinstance(revision, str)
                                   or not re.fullmatch(r"[0-9a-f]{40}", revision)
                                   for name, revision in offers.items())):
                        return self._json(400, {"error": "Invalid verified plugin targets"})
                    return self._json(200, service.update_plugins(request_id=request_id, verified_offers=offers))
                if name == "PluginUpdate" and "request_id" in body:
                    request_id = body["request_id"]
                    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
                        return self._json(400, {"error": "Invalid plugin update request ID"})
                    return self._json(200, service.update_plugins(request_id=request_id))
                if name == "ApplyUpdate" and "target" in body:
                    target = body["target"]
                    if (not isinstance(target, dict)
                            or not isinstance(target.get("channel"), str)
                            or not isinstance(target.get("candidate"), str)
                            or ("check_id" in target and not isinstance(target["check_id"], str))):
                        return self._json(400, {"error": "Invalid update target"})
                    return self._json(200, service.apply_update(displayed_target=target))
                return self._json(200, service.run_command(name))
            return self._json(404, {"error": "not found"})

        def _delete(self):
            """Dispatch DELETE requests and serialize backend removal with restore."""
            route = urlparse(self.path)
            query_del = parse_qs(route.query)
            if route.path == "/api/v1/chat/history":
                from . import chat_agent
                chat_agent.clear_history(service, chat_agent.user_key(self._chat_identity()))
                return self._json(200, {"ok": True})
            if route.path.startswith("/api/v1/netplay/invites/"):
                inv_id = route.path[len("/api/v1/netplay/invites/"):].strip("/")
                deleted = service.netplay_invites.delete_invite(inv_id)
                return self._json(200 if deleted else 404, {"ok": deleted})
            if route.path == "/api/v1/portal/proxy":
                length = int(self.headers.get("Content-Length") or 0)
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target=(query_del.get("url") or [""])[0],
                    sub_path=(query_del.get("path") or [""])[0],
                    method="DELETE",
                    body=raw_body,
                )
            if is_portal_subpath(route.path):
                length = int(self.headers.get("Content-Length") or 0)
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target="", sub_path=self.path, method="DELETE", body=raw_body)
            if route.path == "/api/v1/wanted/missing":
                # Dropping a request, which Wanted could not do: the list was
                # only ever emptied by an import, so a typo went on costing an
                # indexer search on every missing sweep and every RSS pass for
                # a game that does not exist.
                #
                # Game and platform may arrive as query parameters or as a
                # JSON body; a DELETE carrying one is unusual enough that
                # refusing it would just be a papercut.
                query = parse_qs(route.query, keep_blank_values=True)
                body = {}
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    try:
                        body = json.loads(self.rfile.read(length) or b"{}")
                    except (ValueError, TypeError):
                        body = {}
                if not isinstance(body, dict):
                    body = {}
                game = str(body.get("game")
                           or (query.get("game") or [""])[0]).strip()
                has_platform = "platform" in body or "platform" in query
                platform = str(
                    body.get("platform") if "platform" in body
                    else (query.get("platform") or [""])[0]
                ).strip()
                if not game or not has_platform:
                    return self._json(400, {
                        "error": "game and platform are both required"})
                removed = service.drop_request(game, platform)
                return self._json(200 if removed else 404, {"deleted": removed})
            if route.path.startswith("/api/v1/blocklist/"):
                # Lifting a block is a decision, so it is its own verb rather
                # than a flag on an update -- and the reason the entry carried
                # is what the operator read before making it.
                from urllib.parse import unquote

                entry_id = unquote(route.path[len("/api/v1/blocklist/"):])
                outcome = service.unblock_and_recover(entry_id)
                return self._json(200 if outcome.get("deleted") else 404, outcome)
            if route.path.startswith("/api/v1/library/"):
                item_id = route.path[len("/api/v1/library/"):]
                with service._metadata_lock:
                    removed = service.store.delete_item("libraries", item_id)
                    service.reload_libraries()
                return self._json(200 if removed else 404, {"deleted": removed})
            for prefix, key in (("/api/v1/downloadclient/", "download_clients"),
                                ("/api/v1/indexer/", "indexers")):
                if route.path.startswith(prefix):
                    item_id = route.path[len(prefix):]
                    with service._metadata_lock:
                        removed = service.store.delete_item(key, item_id)
                        service.reload_clients()
                    return self._json(200 if removed else 404, {"deleted": removed})
            if route.path.startswith("/api/v1/importlist/"):
                item_id = route.path[len("/api/v1/importlist/"):]
                removed = service.store.delete_item("import_lists", item_id)
                return self._json(200 if removed else 404, {"deleted": removed})
            if route.path.startswith("/api/v1/peer/"):
                peer_id = route.path[len("/api/v1/peer/"):]
                gone = service.federation.revoke(peer_id)
                service.forget_peer_projection(peer_id)
                if gone:
                    service.save_peers()
                return self._json(200 if gone else 404, {"revoked": gone})
            if route.path.startswith("/api/v1/connection/"):
                item_id = route.path[len("/api/v1/connection/"):]
                removed = service.store.delete_item("connections", item_id)
                service.reload_policy()
                return self._json(200 if removed else 404, {"deleted": removed})
            if route.path.startswith("/api/v1/metadataprovider/"):
                item_id = route.path[len("/api/v1/metadataprovider/"):]
                removed = service.delete_metadata_provider(item_id)
                return self._json(200 if removed else 404, {"deleted": removed})
            return self._json(404, {"error": "not found"})

        def _peer_save_put(self, query, length: int):
            """A linked ROMarr storing one save here (save sync).

            The body is the file itself. Refused before it is read when the
            peer is unknown, not allowed, or the file is too large.
            """
            from . import save_sync
            peer = service.federation.authenticate(
                self.headers.get("X-Peer-Id", ""),
                self.headers.get("X-Peer-Token", ""))
            if peer is None or not peer.share_saves:
                self._refuse_body(length)
                return self._json(401 if peer is None else 403,
                                  {"error": "unknown peer" if peer is None
                                   else "save sync is not allowed for you here"})
            if length < 0 or length > save_sync.MAX_SAVE_BYTES:
                self._refuse_body(length)
                return self._json(413, {"error": "that save is too large"})
            data = self.rfile.read(length) if length else b""
            if len(data) != length:
                # The sender stopped early: a cut-off save is never stored.
                return self._json(400, {"error": "the save arrived incomplete"})
            try:
                mtime = float((query.get("mtime") or ["0"])[0] or 0)
            except ValueError:
                mtime = 0.0
            try:
                result = save_sync.serve_put(
                    service.save_folders(), str((query.get("path") or [""])[0]), data,
                    mtime=mtime, claimed_sha=self.headers.get("X-Save-Sha256", ""),
                    expected_sha=self.headers.get("X-Save-Expected", ""),
                    label=peer.name or "linked ROMarr")
            except save_sync.SaveConflict as err:
                return self._json(409, {"error": str(err)})
            except (ValueError, OSError) as err:
                return self._json(400, {"error": str(err)})
            return self._json(200, result)

        def _put(self):
            route = urlparse(self.path)
            query_put = parse_qs(route.query)
            length = int(self.headers.get("Content-Length") or 0)
            if route.path == "/api/v1/portal/proxy":
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target=(query_put.get("url") or [""])[0],
                    sub_path=(query_put.get("path") or [""])[0],
                    method="PUT",
                    body=raw_body,
                )
            if is_portal_subpath(route.path):
                raw_body = self.rfile.read(min(length, 25 * 1024 * 1024)) if length > 0 else b""
                return self._serve_portal_proxy(
                    target="", sub_path=self.path, method="PUT", body=raw_body)
            if route.path == "/api/v1/peer/saves":
                return self._peer_save_put(query_put, length)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "invalid json"})

            if route.path == "/api/v1/config":
                # A blank or masked secret means "unchanged", not "delete it":
                # the settings form never sees the real value (safe_settings
                # removes it), so echoing an empty field back must not wipe a
                # stored secret.
                secret = body.get("_oidc_client_secret")
                if "_oidc_client_secret" in body and secret in ("", "********"):
                    body.pop("_oidc_client_secret")
                # Same rule for the GitHub token; `clear_github_token` empties it.
                if body.pop("clear_github_token", False):
                    body["_github_token"] = ""
                elif "_github_token" in body and body["_github_token"] in ("", "********"):
                    body.pop("_github_token")
                # And for the Nexus Mods key.
                if body.pop("clear_nexus_mods_api_key", False):
                    body[nexus_mods.SETTING_KEY] = ""
                elif body.get(nexus_mods.SETTING_KEY, None) in ("", "********"):
                    body.pop(nexus_mods.SETTING_KEY, None)
                # Serialize public settings writes with the updater launch.
                try:
                    with service._lock:
                        body = service.restore_masked_items(dict(body))
                        if "update_channel" in body and service._installed_update_channel():
                            body.pop("update_channel")
                        try:
                            updated = service.store.update_settings(body)
                        except OSError:
                            return self._json(503, {"error": "Could not save settings to the state database; retry after it is available."})
                        if "redis_url" in body or "redis_password" in body:
                            service.configure_shared_cache()
                        if "flaresolverr_url" in body:
                            hub.configure_flaresolverr(str(updated.get("flaresolverr_url") or ""))
                        if "_github_token" in body:
                            hub.configure_github_token(str(updated.get("_github_token") or ""))
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                if any(str(k).startswith("oidc") or k == "_oidc_client_secret"
                       for k in body):
                    # An SSO change takes effect at the next login attempt,
                    # not the next restart.
                    service.reload_oidc()
                if "dat_path" in body:
                    # A stored path nothing re-reads is a setting that lies;
                    # reload_dats both stores and applies it.
                    service.reload_dats(str(body.get("dat_path") or ""))
                if "platform_folders" in body:
                    # Folder libraries resolve platform slugs from folder names
                    # using platform_folders overrides (#387).
                    service.reload_libraries()
                service.reload_policy()
                updated = service.safe_settings()
                # A library path is only really changed once the running
                # service files ROMs there, not once it is stored.
                path = updated.get("library_path")
                if path:
                    service.library = Path(path)
                return self._json(200, updated)
            return self._json(404, {"error": "not found"})

        def log_message(self, fmt, *args):
            # BaseHTTPRequestHandler logs the complete request target. The
            # GG Requestz credential has to live in that target because the
            # sender cannot attach an authentication header, so redact it
            # before it can reach either stdout or the in-app log ring.
            message = redact_query_credentials(fmt % args)
            if "/api/v1/cloud/oauth/callback" in message:
                # An authorization code and its state are credentials too.
                message = re.sub(r"(/api/v1/cloud/oauth/callback)\?[^\s\"]*",
                                 r"\1?[REDACTED]", message)
            log.info("%s %s", self.address_string(), message)

    return Handler


def _cartridge_install_status(path) -> dict:
    """Expose only the readiness flags needed by the Hub integration card."""
    status = CartridgeHub(path).status()
    return {"can_auto_install": status["can_auto_install"], "installed": status["installed"]}


def _arcade_punks_status(service) -> dict:
    """The Arcade Punks card's state: plugin, link routes and setup hints."""
    from . import arcade_punks
    return arcade_punks.status(service._env, service.clients)


def _compressatorium_status(service) -> dict:
    """The Compressatorium card's state; never the API key itself."""
    from . import compressatorium_plugin
    return compressatorium_plugin.status(service._env)


def _mdm_status() -> dict:
    """The Mister Download Manager card's state; never the API token itself."""
    from . import mdm_plugin
    return mdm_plugin.status()


def serve(port: int = 6868, env: dict[str, str] | None = None):
    service = ROMarr(env, defer_dats=True)
    # Reconcile integration rows that were mid-dispatch when the server
    # died: if the external platform still wants them, reset to searching
    # and re-dispatch; if it doesn't, mark them cancelled.
    try:
        service.store.recover_seerr_dispatches()
    except Exception:
        log.exception("integration recovery skipped (non-fatal)")

    bind_env = env if env is not None else os.environ
    # All ROM Hub plugins and downloaders are strictly opt-in from self-hosted
    # forges (git.romarr.app, git.moveweight.com, git.blizzhackers.net).
    # ROMarr does not auto-install any plugins on startup.

    private_access = str(bind_env.get("ROMARR_PRIVATE_ACCESS") or "").strip().lower() in (
        "1", "true", "yes", "on")
    host = "127.0.0.1" if private_access else str(bind_env.get("ROMARR_HOST") or "0.0.0.0").strip()
    if host in ("127.0.0.1", "localhost", "::1") and (
            Path("/.dockerenv").exists() or bind_env.get("container")):
        log.warning(
            "ROMARR_HOST=%s inside a container only accepts loopback traffic; "
            "Docker port publishing and Gluetun (network_mode: service:gluetun) "
            "will reset external connections. For Docker host access, unset ROMARR_PRIVATE_ACCESS, use ROMARR_HOST=0.0.0.0 in the container and scope the published host port.",
            host,
        )
    ThreadingHTTPServer.request_queue_size = 256
    httpd = ThreadingHTTPServer((host, port), make_handler(service))

    # Native HTTPS, for installs with no reverse proxy in front. Both
    # variables or neither: half a cert is a typo, and refusing to boot over
    # a typo would take the whole service down -- so it logs, serves HTTP,
    # and the operator reads why.
    e = env if env is not None else os.environ
    cert = e.get("ROMARR_SSL_CERT", "")
    key = e.get("ROMARR_SSL_KEY", "")
    scheme = "http"
    if cert or key:
        import ssl
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certfile=cert, keyfile=key or None)
            httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
            scheme = "https"
        except (OSError, ssl.SSLError) as err:
            log.error("could not load ROMARR_SSL_CERT/ROMARR_SSL_KEY (%s); "
                      "serving plain HTTP", err)

    log.info("ROMarr listening on %s://%s:%d, library=%s",
             scheme, host, port, service.library)
    if service.load_dats_in_background():
        log.info("loading DATs in the background; verification waits for them")

    # `docker stop` sends SIGTERM to PID 1, which is this process. Without a
    # handler it is ignored until Docker gives up and sends SIGKILL, and the
    # atexit cleanup (unmounting cloud mounts, stopping rclone) never runs.
    import signal

    def _terminate(signum, frame):
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _terminate)
    except (ValueError, AttributeError, OSError):   # not the main thread, or no SIGTERM
        pass
    service.discord_bot.start()
    try:
        httpd.serve_forever()
    finally:
        service.discord_bot.stop()
        httpd.server_close()
