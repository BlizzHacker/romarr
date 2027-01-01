"""Persistence.

The *arr applications all keep the same things across a restart: what you
asked for, what happened to it, and how you configured the thing. ROMarr kept
all of it in memory, so a restart lost your history and your settings -- which
is the difference between a tool and a demo.

This is a JSON file with a lock unless someone asks for a database, and that
is deliberate: the entire working set is a few thousand events, and an *arr
that needs a database daemon to file ROMs is harder to install than the thing
it automates. With `ROMARR_DATABASE_URL` the same state, changed the same way
(load / mutate / save under one lock), is in tables; see state_tables.py.

Writes are atomic -- written to a sibling temp file and renamed -- because the
alternative is that a crash mid-write leaves a truncated JSON file and the
service will not start again.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

import copy
import json
import logging
import os
import stat
import tempfile
import threading
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field, fields as dataclass_fields, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar

from .platforms import by_slug, resolve

log = logging.getLogger(__name__)


def validate_dat_catalog_platforms(value: Any) -> dict[str, str]:
    """Validate explicit DAT display-name to canonical ROMarr platform bindings.

    Never infer platforms from a DAT title. Case-equivalent catalog duplicates,
    malformed names and aliases cannot become a trusted request mapping.
    """
    if not isinstance(value, dict) or len(value) > 256:
        raise ValueError("DAT catalog mappings must be an object with at most 256 entries")
    out: dict[str, str] = {}
    seen: set[str] = set()
    for catalog, slug in value.items():
        if (not isinstance(catalog, str) or not catalog.strip()
                or catalog != catalog.strip() or len(catalog) > 256
                or any(ord(char) < 32 for char in catalog)):
            raise ValueError("DAT catalog name is empty, malformed, or too long")
        folded = catalog.casefold()
        if folded in seen:
            raise ValueError("Duplicate DAT catalog name; use one mapping per catalog")
        if not isinstance(slug, str) or not slug or len(slug) > 80:
            raise ValueError("DAT mapping must use a canonical platform slug")
        platform = by_slug(slug)
        if platform is None or platform.slug != slug:
            raise ValueError("DAT mapping must use an existing canonical platform slug")
        seen.add(folded)
        out[catalog] = slug
    return out


class StateUnreadable(RuntimeError):
    """The persisted state could not be safely read or migrated.

    Its own class rather than a bare RuntimeError so the entry point can tell
    this apart from a crash and print the fix instead of a traceback.
    """


class StateWriteUncertain(OSError):
    """A replacement is visible, but its crash durability could not be confirmed."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def title_key(value: Any) -> str:
    """Compare titles across punctuation and Latin accents, never across scripts.

    Pokémon and Pokemon are one game; ガ and カ are different words, so
    only Latin letters lose their combining marks. The history table is
    searched by this: a change here needs a schema step that fills it again.
    """
    folded = []
    for char in unicodedata.normalize("NFKC", str(value or "")).casefold():
        if char.isascii() or not unicodedata.name(char, "").startswith("LATIN"):
            folded.append(char)
        else:
            folded.append(unicodedata.normalize("NFKD", char)[0])
    return "".join(c for c in folded if c.isalnum())


def _rows(raw: Any, cls: type) -> list:
    """Rebuild stored dicts into dataclasses, ignoring fields we do not know.

    `cls(**row)` raises TypeError on a key this version has never heard of,
    and that is a state file which cannot be loaded -- an install that will
    not boot because it was once run by a newer ROMarr. Dropping the unknown
    key loses the field and keeps the service.
    """
    known = {f.name for f in dataclass_fields(cls)}
    return [cls(**{k: v for k, v in row.items() if k in known})
            for row in (raw or []) if isinstance(row, dict)]


@dataclass
class Event:
    """One thing that happened, in the sense *arr means by History."""

    kind: str          # grabbed | imported | failed | ignored
    game: str
    platform: str
    release: str = ""
    detail: str = ""
    seeders: int = 0
    size: int = 0
    indexer: str = ""
    # Which library server received it. Empty for events that predate multiple
    # libraries, and for events that never reached one.
    library: str = ""
    at: str = field(default_factory=now_iso)
    patch: dict = field(default_factory=dict)

    # Its row in the history table, once it has one (state_tables.py).
    row_id: ClassVar[int] = 0
    row_saved: ClassVar[bool] = False


@dataclass
class WantedItem:
    """A request that has not been satisfied yet -- *arr's Wanted/Missing."""

    game: str
    platform: str
    added: str = field(default_factory=now_iso)
    attempts: int = 0
    last_error: str = ""
    # When the scheduler last searched for this automatically. Empty means
    # never, which makes a fresh request immediately eligible; together with
    # `attempts` it drives the re-search backoff, so a title that has failed
    # for months is retried weekly rather than hourly.
    searched_at: str = ""
    monitored: bool = True
    # The parts of a game this request wants ("base", "update", "dlc"), on
    # platforms whose games have updates and DLC.
    # Empty means the game itself. See game_packages.normalise_parts.
    parts: list[str] = field(default_factory=list)
    # A release group to favour for this game (RetroArr's per-game preferred
    # group). Empty means no preference.
    preferred_group: str = ""
    # RetroAchievements hashes a download for this request must have to be
    # imported (lowercase MD5). Empty means any release that passes the other
    # import rules. See docs/RETROACHIEVEMENTS.md.
    required_hashes: list[str] = field(default_factory=list)
    # The library file (absolute path) a verified import for this request
    # replaces. Set only together with required hashes; empty means the
    # request adds a game. See docs/RETROACHIEVEMENTS.md.
    replaces: str = ""
    # Release names a replacement's search tries first, such as the No-Intro
    # name of the required release, or of the clean base for a patched one.
    release_names: list[str] = field(default_factory=list)
    # RetroAchievements hashes of clean bases: a download with one is patched,
    # with the patch RetroAchievements lists for a required hash, and imported
    # only when the output has that hash. Set only together with required hashes.
    base_hashes: list[str] = field(default_factory=list)
    # A multi-disc game replaced as a whole set: {"title", "discs": [{"disc",
    # "name", "hash"}], "held": {disc number: {"path", "hash", "release"}},
    # "format_of"}. `replaces` is then the old set's folder, and
    # `required_hashes` every disc's hash. Empty for one file. See
    # disc_set_repair and docs/RETROACHIEVEMENTS.md.
    disc_set: dict = field(default_factory=dict)


@dataclass
class QueueItem:
    """One download ROMarr is waiting on -- what *arr calls Activity.

    This used to live only in the service object, so a restart emptied
    Activity while the download client carried happily on seeding. Losing the
    rows lost the only record of which *game* a finished torrent belongs to:
    the import sweep matches a completed download to its queue row by release
    title, so after a restart it could no longer tell that
    `Super.Metroid.USA.zip` was the SNES request from an hour ago, and skipped
    the file it had just finished downloading.
    """

    game: str
    platform: str
    release: str
    seeders: int
    state: str                # queued | grabbed | imported | failed
    detail: str = ""
    at: str = field(default_factory=now_iso)
    # Identity of the release this row took, as profiles.release_id computes
    # it -- the infohash when the link carried one. Stored so a dead download
    # can be blocklisted by the same identity a later search will compute,
    # without persisting the download URL, which carries the indexer API key.
    release_id: str = ""
    indexer: str = ""
    size: int = 0
    # Whether a failure is the *release's* fault. "qBittorrent rejected it"
    # and "the archive held no ROMs" are; "no download client configured" is
    # not, and blocklisting a release because the operator has not set up a
    # client yet would punish the release for somebody else's mistake.
    release_fault: bool = False
    # The download itself completed; what it holds is of no use here.
    download_complete: bool = False
    # Set once this row's release has been blocklisted, so the sweep that
    # retires dead downloads never does it twice.
    blocklisted: bool = False
    # External platform request identity, when ROMarr was dispatched by
    # an external platform (Cartridge or a custom frontend).
    # Empty for internally-originated requests (UI, /api/request).
    external_request_id: str = ""
    # Absolute, import-verified destinations carried across a restart.
    # A request can be satisfied from any one row, so the list is not
    # necessarily 1:1 with game files; an import-failed row leaves it empty.
    imported_paths: list[str] = field(default_factory=list)
    # The download client's own id for this job, captured when it was handed
    # over (SABnzbd's nzo_id). The import sweep matches on this -- or on the
    # infohash in `release_id` -- before it falls back to the release title,
    # because a client rarely names a job the way the indexer titled it.
    # Empty on rows queued before this field existed; those match by name.
    download_id: str = ""
    # The `romarr_id` of the client row that took the job. A job id is only
    # unique within one client, so a failure the client reports is matched on
    # this and `download_id` together. Empty on rows queued before this field
    # existed; those never match a reported failure and wait for the stall
    # timeout.
    download_client: str = ""
    manual: bool = False
    file_selection_required: bool = False
    selected_file: dict = field(default_factory=dict)
    # The one collection file a client said is missing, kept on the row so
    # retiring it after a restart still blocks only that file.
    failure_scope: str = ""
    # The platform a finished download held no ROM for. A DS game grabbed for
    # a GBA request is a good release of the wrong game, so it is blocked for
    # the platform that refused it and stays available to the other.
    failure_platform: str = ""
    # The RetroAchievements hash the import gate refused this download for,
    # when the hash was its only fault. Carried onto the blocklist entry, so a
    # later request that wants that hash lifts the block.
    refused_hash: str = ""
    retained_torrent_hash: str = ""
    import_preview: dict = field(default_factory=dict)
    import_intent: dict = field(default_factory=dict)
    # The parts the request asked for when this row was grabbed, so an
    # import that brings only some of them can leave the rest on Wanted.
    parts: list[str] = field(default_factory=list)
    # When a client last reported this download waiting its turn or paused
    # (qBittorrent queuedDL / pausedDL / stoppedDL). The stall timeout runs
    # from the later of this and `at`, so a torrent that sat in the queue
    # past the timeout still gets the whole timeout to start once it leaves.
    waited_at: str = ""
    # The first negative liveness observation in a continuous collection stall.
    collection_stall_since: float = 0.0
    # A verified fresh add replaced the torrent instance this row once owned.
    collection_ownership_superseded: bool = False
    # When this row finished importing, so finished rows can be cleared from
    # the queue after a set time (#548). Empty on rows imported before this
    # field existed; those age from `at`.
    imported_at: str = ""
    # How many times a direct download (ROM Hub, a ROM site) arrived as a
    # damaged archive and was fetched again for this row.
    damaged_fetches: int = 0
    # What the Queue page and the API name this row by. A position is not a
    # name: a sweep that drops an earlier row moves every later one. Rows
    # stored before this field existed are given one when they are loaded.
    # Not part of what makes two rows equal.
    id: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        self.id = str(self.id or "") or uuid.uuid4().hex

    def import_again(self) -> None:
        """Hand the row back to the import sweep, without the last answer.

        That the download held no ROM for the platform is what one attempt
        found. The next one decides again, and may fail for a reason that is
        not the release's.
        """
        self.state = "grabbed"
        if self.failure_platform:
            self.release_fault = self.download_complete = False
            self.failure_platform = ""


@dataclass
class SeerrRequest:
    """A durable, resumable integration request.

    An external platform (Cartridge or a custom frontend) submits a
    request by its own identifier. ROMarr persists the row,
    drives the normal search/dispatch pipeline, and reports status back
    through ``GET /api/v1/integration/requests/{id}``. The row outlives
    restarts, so a server that dies mid-handoff can recover and tell the
    peer "your download was already queued, here is the status" instead of
    silently dropping it.

    ``status`` is one of:
      ``searching``    -- accepted, dispatch pipeline running.
      ``dispatching``  -- queue row created; cancel is racy (see
                           ``mark_seerr_dispatching``).
      ``downloading``  -- the download client reports the release active.
      ``available``    -- imported and verified under the library root.
      ``failed``       -- the dispatch pipeline reported an error.
      ``cancelled``    -- the peer cancelled it; not retryable.

    ``error`` carries the last human-readable failure, if any. ``retry``
    is offered only from a ``failed`` state, with a single confirmation
    gate (see ``confirmNoExistingDownload``) when the error is the
    handoff-restart case. ``cancel`` is always offered while the row is
    still actionable (searching / dispatching / downloading).
    """

    external_request_id: str
    platform: str
    game: str = ""
    name: str = ""
    catalog_provider: str = ""
    catalog_id: int = 0
    platform_id: int = 0
    status: str = "accepted"
    error: str = ""
    assets: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)


_UPDATE_TOGGLES = ("update_check", "auto_update", "auto_update_plugins")


def normalize_legacy_update_toggles(settings: dict[str, Any]) -> list[str]:
    """Disable ambiguous update flags from older persisted settings."""
    disabled = []
    for key in _UPDATE_TOGGLES:
        if key in settings and not isinstance(settings[key], bool):
            settings[key] = False
            disabled.append(key)
    return disabled


def _retroachievements_switch(patch: dict[str, Any]) -> dict[str, Any]:
    """The settings with the old import rule and the compatibility switch in step.

    They move together, so an API client or a backup that sets either is
    understood, and turning the switch off cannot leave the old rule on.
    """
    if "retroachievements_compatibility" in patch:
        return dict(patch, import_require_retroachievements=patch["retroachievements_compatibility"])
    if "import_require_retroachievements" in patch:
        return dict(patch, retroachievements_compatibility=patch["import_require_retroachievements"])
    return patch


def _validate_retroachievements_criteria(settings: dict[str, Any]) -> None:
    """Refuse criteria the release ranking cannot apply."""
    for key in ("retroachievements_other_languages", "retroachievements_tagged_releases",
                "import_require_retroachievements", "retroachievements_compatibility"):
        if key in settings and not isinstance(settings[key], bool):
            raise ValueError(f"{key} must be true or false")
    if "retroachievements_prefer" in settings and settings["retroachievements_prefer"] not in ("retail", "patch"):
        raise ValueError("retroachievements_prefer must be retail or patch")


def _validate_update_toggles(settings: dict[str, Any]) -> None:
    """Prevent a truthy non-boolean value from enabling scheduled work."""
    for key in _UPDATE_TOGGLES:
        if key in settings and not isinstance(settings[key], bool):
            raise ValueError(f"{key} must be true or false")


# Defaults are spelled out here rather than scattered through the UI so a fresh
# install and a configured one disagree about nothing.
DEFAULT_SETTINGS: dict[str, Any] = {
    # The built-in chat agent (romarr/chat_agent.py): provider, model and a
    # masked API key. Written only through /api/v1/chat/config.
    "chat_agent": {},
    # Built-in plugins (romarr/builtin_plugins.py): slug -> on/off. Written
    # through /api/v1/plugins/builtin/toggle.
    "builtin_plugins": {},
    # Handheld Sync (romarr/handheld_sync.py): projections folder and an
    # optional RomM address. Its passwords and tokens live in a 0600 file
    # beside romarr.json, never here.
    "handheld_sync": {},
    "soundtrack_sources": "zophar,archive",
    "music_library_root": "",
    # How a friend's server reaches this one, e.g. https://romarr.example.com.
    # Peering is the only feature that needs ROMarr to know its own address:
    # an invitation carries it, and without one the friend who redeems the
    # invitation has nowhere to call back to.
    "public_url": "",
    # Optional host-side FlareSolverr base URL (e.g. http://localhost:8191)
    # used by ROM Hub's broker/downloader when an allowed HTTPS source answers
    # with a Cloudflare challenge. Never passed to untrusted plugin code.
    "flaresolverr_url": "",
    # Extra git forges plugins may be installed from, comma separated. They
    # add to catalogue.DEFAULT_ALLOWED_HOSTS; they never replace it.
    "plugin_hosts": "",
    "romm_public_url": "",
    # --- OpenID Connect sign-in (Authentik or any OIDC IdP) ---
    # Off until an issuer + client id exist. Distinct from forward-auth SSO
    # (sso.py), which believes a reverse proxy's headers; this makes ROMarr
    # the relying party in a real authorization-code + PKCE flow with a
    # "Sign in" button on the login page.
    "oidc_enabled": False,
    "oidc_issuer": "",              # e.g. https://authentik.moveweight.com/application/o/romarr/
    "oidc_client_id": "",
    "oidc_scopes": "openid profile email",
    "oidc_display_name": "SSO",     # the button label
    "oidc_required_group": "",      # empty = any authenticated user
    "oidc_allowed_emails": [],      # empty = no email allowlist
    # Optional manual endpoints; blank = use the issuer's discovery document.
    "oidc_authorize_url": "",
    "oidc_token_url": "",
    "oidc_jwks_uri": "",
    "oidc_userinfo_url": "",
    # Signature verification. On by default; only turn off for a local http
    # IdP you cannot give ROMarr a JWKS for, and know what that means.
    "oidc_verify_signature": True,
    # Confidential-client secret, if the IdP issued one. Underscore prefix
    # marks it a credential so it is masked out of any settings response.
    "_oidc_client_secret": "",
    # A GitHub token for ROM Hub's GitHub API reads (plugin listings of
    # releases, cores, cheats, thumbnails). A token with no scopes is enough.
    # Write-only, like the OIDC secret: never returned by the settings API.
    "_github_token": "",
    # Read ROM hashes from the library server so netplay can match on bytes.
    # Daily and at startup; off only if you never want the traffic.
    "hash_index": True,
    # Media management
    #
    # Empty means "nobody has chosen one", which is what a fresh install is.
    # It used to default to /mnt/roms, and because the service treats a stored
    # path as an operator's decision that outranks the environment, that
    # default silently outranked LIBRARY_PATH and ROMM_LIBRARY on every install
    # -- making both documented variables do nothing at all. It looked correct
    # only because the default matched the path the docs used as an example.
    "library_path": "",
    # Where No-Intro/Redump DATs live, as ROMarr sees it. Applied through
    # reload_dats when saved from the UI, so the setting acts rather than
    # just sits.
    "dat_path": "",
    "decompress_path": "",
    # Explicit, optional DAT header-name -> canonical platform slug associations.
    # No automatic request-aware import reads these mappings yet (Part 2).
    "dat_catalog_platforms": {},
    # Directory shape ROMs are filed in, matching the library server's own
    # setting. "flat" is <root>/<platform>/<rom> (RomM "Structure A"); "nested"
    # is <root>/<platform>/roms/<rom> (RomM "Structure B"). Overridable per
    # library on the Libraries page; this is the default for the primary one.
    "library_layout": "flat",
    # Optional per-platform folder name overrides (e.g. {"win": "Windows",
    # "ps2": "PlayStation 2"}) for libraries that use human-readable or
    # custom directory names instead of RomM's canonical filesystem slugs.
    "platform_folders": {},
    # What to do with English fan translations in a 1G1R set:
    # exclude | fill | prefer | keep_both. See collections.TRANSLATION_POLICIES.
    # keep_both files the translation in the platform's Translations subfolder.
    "translation_policy": "exclude",
    # Which fan-translation languages the policy accepts. "en" preserves the
    # historical English-only behaviour; operators select their own codes
    # under Settings -> Media Management.
    "translation_langs": ["en"],
    # Ordered preferred game languages for language-aware 1G1R filtering
    # (e.g. ["fr", "en"]). Empty preserves region-only 1G1R behaviour.
    "preferred_languages": [],
    # "prefer" keeps a title even when no dump matches the region list (the
    # historical fallback); "strict" treats the list as an allowlist.
    "region_mode": "prefer",
    "rename_on_import": True,
    # Refuse a completed download on a cartridge platform when a DAT for that
    # platform is loaded and the bytes match none of it (#505). Disc sets and
    # arcade romsets keep importing unverified, where exact matching is not
    # always possible; platforms with no DAT loaded are never gated.
    "import_require_verified": True,
    # RetroAchievements compatibility (docs/RETROACHIEVEMENTS.md): one switch
    # that imports a finished download on a cartridge platform ROMarr can hash
    # only when it is a supported release meeting the criteria below, shows
    # Wanted -> Repairs, and keeps supported releases in revision advice.
    # Needs the server's RetroAchievements key. Off by default.
    "retroachievements_compatibility": False,
    # The import rule alone, from before the switch; read once into it.
    "import_require_retroachievements": False,
    # Release criteria. They rank and filter a set's supported releases
    # wherever ROMarr lists them. The defaults show every supported release,
    # English first.
    "retroachievements_other_languages": True,
    "retroachievements_prefer": "retail",
    "retroachievements_tagged_releases": True,
    "prefer_hardlinks": False,
    "switch_attach_extras": True,   # file Switch updates/DLC in <game>/update|dlc
    # Compress each imported Switch .nsp to .nsz through the
    # configured Compressatorium (see switch_compress). Off by default: it
    # needs the service and the operator's prod.keys mounted into it.
    "compress_switch_imports": False,
    # Also compress .xci to .xcz. Separate and off by default: Compressatorium
    # rarely rebuilds an XCI byte for byte, so most XCI jobs fail their
    # round-trip and keep the original.
    "compress_switch_xci": False,
    # "<solid|block>:<level>", level 1-22. An .xci is always sent as block.
    "nsz_compression": "block:18",
    # Turn each imported Switch .nsz into an .nsp with ROMarr's built-in
    # converter (switch_nsz), for players that cannot read NSZ. Needs no keys.
    # Off by default, and never on together with compress_switch_imports.
    "decompress_switch_imports": False,
    # The operator's own prod.keys (a file or the folder holding it), used only
    # by the external nsz tool for NSP to NSZ and XCI/XCZ. ROMarr ships, fetches
    # and copies no keys; "" means none set.
    "switch_keys_path": "",
    "keep_update_versions": 0,      # update_retention.py: 0 keeps every update
    "ui_language": "",              # i18n.py: "" follows the browser
    "lancache_steam_prefill": "",   # lancache.py: path to SteamPrefill; "" is off
    "lancache_epic_prefill": "",    # lancache.py: path to EpicPrefill; "" is off
    "lancache_battlenet_prefill": "",  # lancache.py: path to BattleNetPrefill; "" is off
    "lancache_prefill_interval_hours": 0,  # 0 = manual only
    "lancache_prefill_mode": "selected",
    "lancache_prefill_os": "windows",
    "nexus_mods_api_key": "",  # nexus_mods.py: the user's own key; "" turns trending mods off
    "lancache_address": "",   # lancache.py: the cache's IP, for the DNS check; "" = any private address
    "game_package_folders": True,   # RomM libraries: base/update/DLC in <Title>/, update/, dlc/
    "retain_downloads_after_import": True,
    "watch_import_folder": "",
    "watch_import_move": False,
    "overwrite_existing": False,
    # Profile: for ROMs the meaningful axis is region and revision, not
    # bitrate -- this is the games equivalent of a quality profile.
    "preferred_regions": ["USA", "World", "Europe", "Japan"],
    "region_scores": {},
    "allow_beta": False,
    "allow_rom_hacks": False,
    # Acquisition & release profiles (global and per-system).
    # 0 defers max_size_mb to each platform's native medium ceiling (`Platform.max_size`).
    "min_seeders": 1,
    # Usenet: refuse posts younger than N minutes (propagation) and older
    # than N days (the news server's retention). 0 turns either off.
    "preferred_protocol": "auto",
    "usenet_minimum_age_minutes": 0,
    "usenet_retention_days": 0,
    "min_size_mb": 0,
    "max_size_mb": 0,
    "size_preference": "auto",       # auto | smaller | larger | none
    "size_weight": 0,
    "preferred_terms": [],
    "excluded_terms": [],
    "required_terms": [],
    "ignored_dlc": [],
    "video_standard": "",
    "video_standard_strict": False,
    "preferred_formats": {},
    "platform_profiles": {},         # slug -> {min_size_mb, max_size_mb, ...}
    "platform_sources": {},          # slug -> [allowed source ids: "prowlarr", "indexer:<id>", "indexer-type:<type>", "hub:<plugin>"]
    "protocol": "torrent",       # Legacy settings API key. Grabs use the release protocol.
    # Remote path mappings, the same concept Radarr and Sonarr expose.
    #
    # A download client reports the path it sees. When the client and this
    # service are different containers or hosts, that path means nothing here:
    # qBittorrent says /mnt/usb1/Downloads/game.zip and this process has that
    # volume mounted somewhere else, or not at all. Without a translation the
    # import fails with "download path does not exist" while the file is
    # sitting right there.
    #
    # Each entry is {"remote": "<what the client says>", "local": "<what we see>"}.
    "remote_path_mappings": [],
    # Import lists: titles fed into Wanted on the List Sync schedule. Each
    # entry keeps a ledger of what it already added, so a list re-syncing
    # never resurrects a title that was acquired and fulfilled.
    "import_lists": [],
    "discover_saved_filters": [],   # see discover_saved.py
    # 1.30.0 (#580, #582, #583, #585). Each is off or blank until the
    # operator sets it, so an upgrade changes nothing on its own.
    "auto_play_time": False,   # keep locally observed game time in the journal
    "discord_presence_enabled": False,  # show the game ROMarr launched in Discord
    "discord_presence_client_id": "",   # your Discord application ID (digits); needed to show presence
    "redis_url": "",                    # redis://host:6379/0 to share caches between instances
    "redis_password": "",
    "share_stats_with_friends": False,  # let confirmed friends see the stats summary
    "custom_themes": [],            # see ui_themes.py
    "owned_devices": [],
    "list_sync_interval_hours": 6,
    # Download clients and indexers, each a list of stored configurations.
    #
    # These used to come from environment variables only, which meant the
    # Settings pages could show them and not change them -- you had to edit a
    # file and restart to add a client. On first run the environment is read
    # once to seed these, so an existing install keeps working, and after that
    # the store is authoritative.
    "download_clients": [],
    "indexers": [],
    # Behaviour
    "auto_import": True,
    "rescan_after_import": True,
    "reconcile_after_import": True,
    # Scan every finished download with ClamAV before it is imported (see
    # clamav.py). The address is clamd's: tcp://host:3310, or a socket path.
    "clamav_enabled": False,
    "clamav_address": "",
    # Allow non-executable data files (e.g. >4 GiB PC repack .bin blobs or disc
    # images) that exceed ClamAV's StreamMaxLength / 4 GiB hard ceiling to
    # import after all scannable files (including executables) pass ClamAV.
    "clamav_skip_oversized": False,
    "scanner_defender_enabled": False,
    "scanner_mwm_enabled": False,
    "scanner_mwm_url": "",
    "scanner_vt_enabled": False,
    # Scan what an archive unpacks to, as well as the archive itself, before
    # it is published. Hash-based and some local scanners never look inside
    # a 7z or RAR, so the extracted files are the bytes that matter.
    "scan_extracted_files": True,
    # Unpack FitGirl and DODI PC repacks into a game folder before import,
    # with innoextract and bsdtar, never by running the installer. Off by
    # default, and only ever used with a malware scanner turned on (see
    # repack_unpack.py). A repack that cannot be unpacked imports as before.
    "unpack_pc_repacks": False,
    # Failed download handling, the same idea Radarr and Sonarr have: a
    # release that could not be downloaded is not one to choose again. When
    # on, a download that the client refused, that finished with no ROMs in
    # it, or that stalled is added to the blocklist and the next best release
    # is grabbed in its place. Without this the next missing/RSS sweep re-runs
    # the same scorer over the same results and picks the same dead file.
    "blocklist_failed_downloads": True,
    # When on, retired/blocklisted failed downloads are removed from the
    # Activity queue automatically once logged to History and returned to Wanted.
    "auto_clear_failed_queue": True,
    # Hours an imported row stays in the queue before it is cleared
    # automatically (#548). 0 keeps imported rows until cleared by hand.
    "auto_clear_imported_queue_hours": 0,
    # How long a grabbed download may sit without finishing before it counts
    # as stalled, in minutes. 0 disables stall detection entirely, leaving
    # only outright failures to be retired. Generous by default: a large disc
    # image on a thin swarm is slow, not dead.
    "stalled_timeout_minutes": 180,
    "collection_batch_interval_minutes": 10,
    # Maximum number of rows kept in the Activity queue (50-50,000). Failed
    # entries are trimmed before active downloads when the cap is reached.
    "max_queue": 500,
    # The clock. Zero disables a job; the scheduler reads these live, so a
    # change applies at the next tick without a restart.
    #
    # Import polls often because it is cheap and the person is usually
    # waiting; the missing search is hours apart because hammering indexers
    # for titles that were not there this morning is how trackers hand out
    # bans; RSS fills the gap between those sweeps by watching what is new
    # instead of asking again for everything.
    "auto_import_interval_minutes": 1,
    "search_missing_interval_hours": 12,
    "rss_sync_interval_minutes": 60,
    # Whether to ask github.com once a day if a newer ROMarr exists.
    "update_check": True,
    # Whether the daily check also APPLIES the update (git installs only; a
    # container cannot update itself and will say so). Off by default: an
    # appliance that reboots itself should be one the operator asked for.
    "auto_update": False,
    # "stable" follows release tags; "nightly" follows origin/main.
    "update_channel": "stable",
    # Whether the daily check also refreshes ROM Hub plugins from their own
    # git sources. Each plugin's source and ref are what `plugin install`
    # already recorded, so this re-runs that install to the latest commit.
    "auto_update_plugins": False,
}


@dataclass(frozen=True)
class SwitchCompressionJob:
    """A Switch compression submission that can outlive ROMarr."""

    source: str
    platform: str
    game: str
    endpoint: str
    job_id: str = ""
    previous_ids: tuple[str, ...] = ()
    library_root: str = ""
    library_id: str = ""


def _with_queue_ids(raw: Any) -> Any:
    """Stored queue rows, each with an id.

    One written before rows had ids gets the same id every time the same file
    is read, so it holds across a restart without writing at start-up.
    """
    if not isinstance(raw, list):
        return raw
    return [{**row, "id": uuid.uuid5(uuid.NAMESPACE_OID, json.dumps(
                [at, *(str(row.get(k)) for k in ("game", "platform", "release", "at"))])).hex}
            if isinstance(row, dict) and not row.get("id") else row
            for at, row in enumerate(raw)]


class Store:
    """Everything ROMarr remembers."""

    # Past this the history file grows without bound and nobody reads the tail.
    MAX_EVENTS = 2000
    # The most events one read returns where the state is in tables, which
    # keep all of them.
    HISTORY_LIMIT = 10_000

    # The queue is live state, not a log: rows leave it when they import or
    # are cleared. The cap defaults to 500 and is configurable via settings
    # (`max_queue`, between MIN_QUEUE and MAX_QUEUE_LIMIT).
    MAX_QUEUE = 500
    MIN_QUEUE = 50
    MAX_QUEUE_LIMIT = 50_000

    @classmethod
    def parse_max_queue(cls, value: Any) -> int:
        """Validate a user-supplied max_queue setting."""
        if isinstance(value, bool):
            raise ValueError(
                f"max_queue must be a whole number between {cls.MIN_QUEUE} and {cls.MAX_QUEUE_LIMIT}"
            )
        try:
            parsed = int(str(value).strip()) if isinstance(value, str) else int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"max_queue must be a whole number between {cls.MIN_QUEUE} and {cls.MAX_QUEUE_LIMIT}"
            ) from exc
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(
                f"max_queue must be a whole number between {cls.MIN_QUEUE} and {cls.MAX_QUEUE_LIMIT}"
            )
        if not (cls.MIN_QUEUE <= parsed <= cls.MAX_QUEUE_LIMIT):
            raise ValueError(
                f"max_queue must be between {cls.MIN_QUEUE} and {cls.MAX_QUEUE_LIMIT}"
            )
        return parsed

    @property
    def queue_limit(self) -> int:
        raw = self.settings.get("max_queue", self.MAX_QUEUE)
        try:
            return self.parse_max_queue(raw)
        except ValueError:
            return self.MAX_QUEUE

    #: Rows that are finished with; anything else is still being worked on.
    TERMINAL_QUEUE_STATES = ("failed", "import-failed", "imported")

    @property
    def queue_active(self) -> int:
        """Rows still downloading, waiting or awaiting import."""
        with self._lock:
            return sum(1 for q in self.queue if q.state not in self.TERMINAL_QUEUE_STATES)

    def widget_counts(self) -> dict:
        """Read dashboard scalars from one in-memory snapshot."""
        with self._lock:
            queued = failed = 0
            for row in self.queue:
                if row.state in ("failed", "import-failed"):
                    failed += 1
                elif row.state not in self.TERMINAL_QUEUE_STATES:
                    queued += 1
            last_import = next(
                (event.at for event in reversed(self.events) if event.kind == "imported"),
                None,
            )
            return {"wanted": len(self.wanted), "queued": queued, "failed": failed,
                    "last_import": last_import}

    @property
    def queue_room(self) -> int:
        """How many more downloads fit under the queue cap."""
        return max(0, self.queue_limit - self.queue_active)

    def _trim_queue_locked(self, *, allow_active: bool = False) -> None:
        """Bring the queue down to the cap by dropping finished rows only.

        Failed rows go first, then imported ones, oldest first. A row that is
        still downloading is never dropped: it is the only record of which
        game a finished download belongs to, and dropping it left finished
        downloads in the client that nothing ever imported, an invisible
        backlog once a large collection set filled the queue. Grabs that
        respect the cap (collection sets) wait for room instead.
        """
        limit = self.queue_limit
        excess = len(self.queue) - limit
        if excess <= 0:
            return
        drop_indices: set[int] = set()
        for states in (("failed", "import-failed"), ("imported",)):
            for idx, row in enumerate(self.queue):
                if len(drop_indices) >= excess:
                    break
                if row.state in states:
                    drop_indices.add(idx)
        if drop_indices:
            self.queue = [row for idx, row in enumerate(self.queue) if idx not in drop_indices]
        # Last resort so the file can never grow without bound: past the
        # hard ceiling, the oldest rows go whatever their state.
        if len(self.queue) > self.MAX_QUEUE_LIMIT:
            self.queue = self.queue[-self.MAX_QUEUE_LIMIT:]

    def __init__(self, path: str | Path, database: Any = "env", *, env=None):
        self.path = Path(path)
        self._lock = threading.RLock()
        env = os.environ if env is None else env
        from .state_crypto import StateCryptoError, from_env as state_crypto_from_env
        try:
            self.state_crypto, self._allow_state_migration = state_crypto_from_env(env, self.path)
        except StateCryptoError as err:
            raise StateUnreadable(str(err)) from None
        # ROMARR_DATABASE_URL moves the same document into SQLite, Postgres or
        # MariaDB (see state_db.py). "env" reads that variable; None forces
        # the file; tests pass a StateDatabase directly.
        if database == "env":
            from .state_db import from_env
            database = from_env(env)
        self.database = database
        # Deep, not shallow. DEFAULT_SETTINGS holds mutable lists
        # (download_clients, indexers, preferred_regions); a shallow copy hands
        # every Store the *same* list objects, so appending a client in one
        # place silently appends it everywhere -- including into the module
        # default, which then leaks into every Store created afterwards.
        self.settings: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        self.events: list[Event] = []
        self.wanted: list[WantedItem] = []
        self.queue: list[QueueItem] = []
        self._switch_compression: dict[str, SwitchCompressionJob] = {}
        # Each indexer's backoff (romarr.indexer_status), kept so a restart
        # does not send the next grab straight back to an indexer that asked
        # ROMarr to wait. Not a setting: never shown or changed through the
        # config API.
        self.indexer_backoff: dict[str, Any] = {}
        # Another ROMarr has claimed the database since: nothing is saved.
        self.taken_over = False
        # The last save has been made. One after it also writes what an older
        # version would read, or that would lack the change.
        self._stopping = False
        # In a database the state is in tables, unless it is encrypted: that
        # seals it as one document.
        self.tables = None
        if self.database is not None and self.state_crypto is None:
            from .state_tables import StateTables
            if self._reads(self.database.holds_any_text):
                self.tables = StateTables(self.database)
            else:
                log.warning("The state database does not use UTF-8, so the state stays one document "
                            "there. Create it with ENCODING 'UTF8' to have it in tables.")
        self.load()

    # -- persistence -------------------------------------------------------

    def _database_text(self) -> str | None:
        return self._reads(self.database.read)

    @staticmethod
    def _reads(read):
        """Read the database without adopting defaults on a connection error."""
        from .state_db import DatabaseUnavailable
        try:
            return read()
        except DatabaseUnavailable:
            raise
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            raise StateUnreadable(
                f"the state database could not be read ({type(err).__name__}); "
                "starting from defaults would overwrite it. Fix the database "
                "connection and start ROMarr again.") from None

    def _claim_database(self, text: str | None, *, seed: bool) -> bool:
        """Take over as the instance that writes here, now `text` is known good.

        Never sooner: an instance that cannot read the state (a wrong key, a
        damaged document) must not stop the one that is using it. With `seed`,
        `text` came from the state file and fills a database that holds
        nothing: here as the document, with tables in `copy_in`. False when
        the previous owner saved after `text` was read.
        """
        if self.tables is not None and seed:
            text = seed = None
        try:
            stored = self.database.claim(text if seed else None)
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            raise StateUnreadable(
                f"the state database could not be claimed ({type(err).__name__}). "
                "Check that its user may write to it and start ROMarr again.") from None
        return stored == text

    def _note_taken_over(self) -> None:
        """Remember, and say once, that another ROMarr owns the database."""
        if not self.taken_over:
            from .state_db import describe
            log.error("Another ROMarr started with the same state database, %s. This one no longer "
                      "saves anything and has stopped its scheduled work. Stop one of them, or give "
                      "each its own database.", describe(self.database.url))
        self.taken_over = True

    def replaced(self) -> bool:
        """Ask the database whether another ROMarr has taken it over.

        A database that does not answer changes nothing: that is an outage,
        not a new owner.
        """
        if self.database is not None:
            try:
                owned = self.database.owned()
            except Exception as err:  # noqa: BLE001 - drivers share no base class
                log.debug("could not check who owns the state database: %s", type(err).__name__)
                return self.taken_over
            if owned:
                if self.taken_over and self.tables is not None:
                    self.tables.was_away()
                self.taken_over = False
            else:
                self._note_taken_over()
        return self.taken_over

    def _file_text(self) -> str | None:
        """Read state without adopting a symlink, hardlink or special file in protected mode."""
        if self.state_crypto is None:
            return self.path.read_text(encoding="utf-8") if self.path.exists() else None
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise StateUnreadable("Cannot safely open protected state. Use a regular state file, not a symlink.") from None
        with os.fdopen(fd, "r", encoding="utf-8") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StateUnreadable("Protected state must be a regular file with no hardlinks.")
            return source.read()

    def _read_text(self) -> tuple[str | None, bool]:
        """Read persisted text; mark a filesystem snapshot that may seed an empty DB."""
        if self.database is not None:
            text = self._database_text()
            if text is not None:
                return text, False
        text = self._file_text()
        return text, text is not None and self.database is not None

    def _to_database(self, write) -> None:
        """Run `write`, turning every way it can fail into an OSError.

        `write` returns False when it had nothing to write, which says
        nothing about who owns the database.
        """
        from .state_db import DatabaseTakenOver
        try:
            wrote = write()
        except DatabaseTakenOver:
            self._note_taken_over()
            raise OSError("another ROMarr has taken over the state database") from None
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            raise OSError(f"state database write failed: {type(err).__name__}") from None
        if wrote is not False:
            self.taken_over = False

    def close(self) -> None:
        """The last save, on an orderly stop. An older ROMarr could carry on from it."""
        if self.database is None:
            return
        with self._lock:
            self._stopping = self.database.stopping = True
            try:
                if self.tables is not None:
                    self._to_database(lambda: self.tables.last_save(self))
            except OSError as err:
                log.error("The last save, with what an older version would read, failed: %s", err)
            for moved in getattr(self.tables, "files", ()):
                try:
                    self._to_database(moved.leave)
                except OSError as err:
                    log.error("Could not write %s for use without the database: %s", moved.path.name, err)
            self.database.close()

    def _write_state(self, document: str | dict, *, sync: bool = False) -> None:
        """Replace persisted state atomically; never stage plaintext when protected."""
        if self.database is not None:
            text = json.dumps(document, indent=1) if isinstance(document, dict) else document
            self._to_database(lambda: self.database.write(text))
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".romarr-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                if isinstance(document, dict):
                    json.dump(document, out, indent=1)
                else:
                    out.write(document)
                if sync:
                    out.flush()
                    os.fsync(out.fileno())
            os.replace(tmp, self.path)
            tmp = None
            if sync:
                try:
                    dir_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError as err:
                    raise StateWriteUncertain("State replaced; directory sync failed") from err
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def encrypted_snapshot(self) -> str | None:
        """Return the authenticated ciphertext actually persisted, never a legacy file fallback."""
        if self.state_crypto is None:
            raise StateUnreadable("Encrypted state is not enabled.")
        with self._lock:
            text = self._database_text() if self.database is not None else self._file_text()
            if text is not None:
                try:
                    self.state_crypto.open(json.loads(text))
                except ValueError:
                    raise StateUnreadable("Cannot authenticate the persisted snapshot; no backup was written.") from None
            return text

    def load(self) -> None:
        """Read the state, first moving it into the database's tables when it is not there yet."""
        if self.tables is None:
            return self._load_document()
        # Each way ends by asking again, now that the database is claimed: its
        # previous owner may have saved, or moved the state in, a moment ago.
        while True:
            if self.tables.in_use():
                self._load_tables()
                if self.tables.unchanged() and self.tables.in_use():
                    return None
            else:
                self._load_document()
                if not self.tables.in_use():
                    return self.tables.copy_in(self)

    def _load_tables(self) -> None:
        """Read the state from the tables and take the database over."""
        from .state_tables import with_ids
        state = self.tables.load(self.MAX_EVENTS)
        self._adopt(state, with_ids(state))
        # Only now that it is known to be readable.
        self._claim_database(None, seed=False)
        self.tables.upgrade()

    def _adopt(self, raw: dict, events: list[Event] | None = None) -> None:
        """Make a state document's content the state in memory."""
        with self._lock:
            stored = raw.get("settings") or {}
            settings = {**copy.deepcopy(DEFAULT_SETTINGS), **stored}
            for key in normalize_legacy_update_toggles(settings):
                log.warning("Invalid stored setting %s; disabled it", key)
            if "retroachievements_compatibility" not in stored and stored.get("import_require_retroachievements") is True:
                # The import rule became part of the one compatibility switch.
                settings["retroachievements_compatibility"] = True
            events = _rows(raw.get("events"), Event) if events is None else events
            wanted = _rows(raw.get("wanted"), WantedItem)
            queue = _rows(_with_queue_ids(raw.get("queue")), QueueItem)
            switch = {job.source: job
                      for job in _rows(raw.get("switch_compression"), SwitchCompressionJob)}
            backoff = raw.get("indexer_backoff")
            self.settings, self.events, self.wanted, self.queue = settings, events, wanted, queue
            self._switch_compression = switch
            self.indexer_backoff = {
                name: row for name, row in (backoff if isinstance(backoff, dict) else {}).items()
                if isinstance(row, dict)}

    def _load_document(self) -> None:
        """Load authenticated state or deliberately migrate one validated local JSON file."""
        from .state_crypto import StateCryptoError
        try:
            text, seed_db = self._read_text()
        except (OSError, UnicodeError):
            raise StateUnreadable(
                f"{self.path} exists but cannot be read. Starting from defaults would "
                "overwrite the API key, password hash and request history and could "
                "leave the install unclaimed. Fix the ownership or permissions and "
                "start ROMarr again."
            ) from None
        if self.state_crypto is not None and self.database is not None and self._reads(
                lambda: self.database.query(lambda tx: tx.document("tables"))):
            raise StateUnreadable(
                "This database holds ROMarr's state unencrypted, in tables, and ROMarr will not "
                "encrypt it in place. Use a fresh database and an authenticated encrypted JSON "
                "snapshot; old databases and their backups may retain plaintext.")
        if text is None:
            if self.database is not None and not self._claim_database(None, seed=False):
                self.load()
            return
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as err:
            if self.state_crypto is not None or text.lstrip().startswith('["romarr-state-'):
                raise StateUnreadable("Stored ROMarr state is damaged; restore an intact backup.") from None
            if self.database is not None:
                raise StateUnreadable(
                    f"The state in {self.path if seed_db else 'the state database'} is not valid JSON "
                    f"({err}). Starting from defaults would overwrite it. Restore an intact copy and "
                    "start ROMarr again.") from None
            # Preserve the existing recovery behaviour for legacy plaintext installations.
            log.warning("could not read %s (%s); starting from defaults", self.path, err)
            return
        migrate = False
        if isinstance(raw, list):
            if self.state_crypto is None:
                raise StateUnreadable("Encrypted ROMarr data requires ROMARR_ENCRYPT_STATE=1 and the original key.")
            try:
                raw = json.loads(self.state_crypto.open(raw))
            except (StateCryptoError, json.JSONDecodeError):
                raise StateUnreadable(
                    "Cannot authenticate or decode encrypted state; restore the original key "
                    "and an intact backup.") from None
        elif self.state_crypto is not None:
            if self.database is not None:
                raise StateUnreadable(
                    "ROMarr will not migrate a plaintext database in place. Use a fresh database "
                    "and an authenticated encrypted JSON snapshot; old databases and their backups may retain plaintext.")
            if not self._allow_state_migration:
                raise StateUnreadable(
                    "Plaintext state was not changed. After securing a rollback copy, set "
                    "ROMARR_MIGRATE_PLAINTEXT_STATE=1 for one startup to encrypt it.")
            migrate = True
        if not isinstance(raw, dict) or (self.state_crypto is not None
                                        and not isinstance(raw.get("settings"), dict)):
            raise StateUnreadable("Stored ROMarr state does not have a valid settings document.")
        with self._lock:
            self._adopt(raw)
            if self.database is not None:
                # Only now that every row has been read: state that cannot be
                # used must not be copied in or stop the instance using it.
                if not self._claim_database(text, seed=seed_db):
                    self._load_document()
                    return
                if seed_db and self.tables is None:
                    log.warning("Copied validated state into the database; the original file is retained.")
            if migrate:
                try:
                    self._write_state(json.dumps(self.state_crypto.seal(text)), sync=True)
                except (OSError, StateCryptoError):
                    raise StateUnreadable("State conversion could not be committed; check storage before starting ROMarr again.") from None
                log.warning("Encrypted the local state file. Secure or retire older plaintext backups separately.")

    def document_text(self) -> str:
        """The state as `romarr.json` would hold it now."""
        with self._lock:
            return json.dumps(self.document(), indent=1)

    def document(self) -> dict:
        """The state as one JSON document. Its parts are the live ones, not copies."""
        with self._lock:
            out = {
                "settings": self.settings,
                "events": [asdict(e) for e in self.events[-self.MAX_EVENTS:]],
                "wanted": [asdict(w) for w in self.wanted],
                "queue": [asdict(q) for q in self.queue],
                "switch_compression": [asdict(j) for j in self._switch_compression.values()],
            }
            if self.indexer_backoff:
                out["indexer_backoff"] = self.indexer_backoff
            return out

    def save(self, *, raise_on_error: bool = False) -> None:
        """Write the state atomically while holding the Store lock.

        To the file, or to the database as one document, or only the rows that
        changed when the state is in tables.
        """
        with self._lock:
            try:
                if self.tables is not None:
                    # A job or request may still finish after the last save.
                    write = self.tables.last_save if self._stopping else self.tables.save
                    self._to_database(lambda: write(self))
                    return
                payload = self.document()
                document = (json.dumps(self.state_crypto.seal(json.dumps(payload, indent=1)))
                            if self.state_crypto is not None else payload)
                self._write_state(document, sync=self.state_crypto is not None)
            except OSError as err:
                log.warning("Could not write ROMarr state (%s)", type(err).__name__)
                if raise_on_error:
                    raise

    def game_manual(self, key: str) -> dict:
        """Read the single manual reference bound to a library game."""
        with self._lock:
            table = self.settings.get("_game_manuals")
            row = table.get(key) if isinstance(table, dict) else None
            return dict(row) if isinstance(row, dict) else {}

    def set_game_manual(self, key: str, value: dict) -> None:
        """Durably replace or clear a single game manual reference."""
        with self._lock:
            previous = self.settings.get("_game_manuals")
            changed = dict(previous) if isinstance(previous, dict) else {}
            if value:
                changed[key] = dict(value)
            else:
                changed.pop(key, None)
            self.settings["_game_manuals"] = changed
            try:
                self.save(raise_on_error=True)
            except OSError:
                if previous is None:
                    self.settings.pop("_game_manuals", None)
                else:
                    self.settings["_game_manuals"] = previous
                raise

    def item_tags(self) -> dict[str, list[str]]:
        """Take a snapshot for a whole page, filter, or export."""
        with self._lock:
            return {key: list(value) for key, value in
                    (self.settings.get("_tags") or {}).items()}

    def item_tags_for(self, item_id: str) -> list[str]:
        with self._lock:
            return list((self.settings.get("_tags") or {}).get(item_id) or ())

    def update_item_tags(self, item_ids: list[str], add=None, remove=None) -> dict[str, list[str]]:
        """Persist a whole selection atomically, or leave it unchanged."""
        from .upgrade import merge_tags

        with self._lock:
            previous = self.settings.get("_tags")
            tags = dict(previous or {})
            updated = {}
            for key in dict.fromkeys(item_ids):
                result = merge_tags(tags.get(key), add, remove)
                if result:
                    tags[key] = result
                else:
                    tags.pop(key, None)
                updated[key] = result
            if tags == (previous or {}):
                return updated
            self.settings["_tags"] = tags
            try:
                self.save(raise_on_error=True)
            except OSError:
                if previous is None:
                    self.settings.pop("_tags", None)
                else:
                    self.settings["_tags"] = previous
                raise
            return updated

    def track_switch_compression(self, job: SwitchCompressionJob) -> None:
        """Persist the conversion before the service may remove the source."""
        with self._lock:
            previous = self._switch_compression.get(job.source)
            self._switch_compression[job.source] = job
            try:
                # Before submitting, a durable snapshot is required. After
                # acknowledgement, keep the ID in memory even if saving fails.
                self.save(raise_on_error=not job.job_id)
            except OSError:
                if previous is None:
                    self._switch_compression.pop(job.source, None)
                else:
                    self._switch_compression[job.source] = previous
                raise

    def switch_compression_job(self, source: str) -> SwitchCompressionJob | None:
        """Read the currently tracked job for an imported path."""
        with self._lock:
            return self._switch_compression.get(source)

    def pending_switch_compression(self) -> tuple[SwitchCompressionJob, ...]:
        """Return tracked conversion jobs without exposing the mutable store."""
        with self._lock:
            return tuple(self._switch_compression.values())

    def finish_switch_compression(self, event: Event, source: str, output: str, *, job_id: str) -> bool:
        """Replace existing references and retire only the matching job."""
        with self._lock:
            tracked = self._switch_compression.get(source)
            if tracked is not None and tracked.job_id != job_id:
                return False
            if output:
                for row in self.queue:
                    if source in row.imported_paths:
                        row.imported_paths = [output if p == source else p for p in row.imported_paths]
                for request in self.settings.get("integration_requests", []):
                    assets = request.get("assets") or []
                    if source in assets:
                        request["assets"] = [output if p == source else p for p in assets]
                        request["updated_at"] = now_iso()
            self._switch_compression.pop(source, None)
            self.record(event)
            return True

    # -- history -----------------------------------------------------------

    def record(self, event: Event, *, durable: bool = False) -> Event:
        with self._lock:
            self.events.append(event)
            if durable:
                try:
                    self.save(raise_on_error=True)
                except OSError:
                    # Not a copy from before: the save may have added what it found in the database.
                    self.events[:] = [e for e in self.events if e is not event]
                    raise
            if len(self.events) > self.MAX_EVENTS:
                del self.events[: len(self.events) - self.MAX_EVENTS]
            if durable:
                return event
        self.save()
        return event

    def history(self, limit: int = 100, kind: str = "", *, platform: str = "", title: str = "",
                patch_base: str = "") -> list[dict]:
        """Events, newest first: one kind, one platform, one game (by `title_key`), or all.

        Memory holds the newest `MAX_EVENTS`. Older ones exist only where the
        state is in tables, and are read when the newest are not enough.
        """
        limit = min(limit, self.HISTORY_LIMIT) if limit > 0 else self.MAX_EVENTS
        wanted = title_key(title)
        found = []
        with self._lock:
            for event in reversed(self.events):
                if len(found) >= limit:
                    break
                if ((not kind or event.kind == kind)
                        and (not platform or event.platform == platform)
                        and (not title or title_key(event.game) == wanted)
                        and (not patch_base or str((event.patch or {}).get("base_id")) == patch_base)):
                    found.append(asdict(event))
            before = self._before_memory()
        if before is None or len(found) >= limit:
            return found
        try:
            older = self.tables.older_history(limit - len(found), kind=kind, platform=platform,
                                              title=title, patch_base=patch_base, before=before)
        except Exception as err:  # noqa: BLE001 - drivers share no base class
            log.warning("could not read older history: %s", type(err).__name__)
            return found
        return found + [asdict(event) for event in _rows(older, Event)]

    def _before_memory(self) -> int | None:
        """The id every event that is only in the table is below; None when there are none."""
        first = next((e.row_id for e in self.events if e.row_id), 0)
        return first if self.tables is not None and first > 1 else None

    def history_counts(self) -> list[tuple[str, str, str, int]]:
        """How many events there are of each kind, platform and indexer."""
        with self._lock:
            counts = Counter((e.kind, e.platform, e.indexer) for e in self.events)
            before = self._before_memory()
        if before is not None:
            try:
                for kind, platform, indexer, count in self.tables.older_counts(before):
                    counts[kind, platform, indexer] += count
            except Exception as err:  # noqa: BLE001 - drivers share no base class
                log.warning("could not count older history: %s", type(err).__name__)
        return [(*key, count) for key, count in counts.items()]

    # -- wanted ------------------------------------------------------------

    def want(self, game: str, platform: str, monitored: bool = True,
             parts=None, *, parts_if_new=None, durable: bool = False) -> WantedItem:
        """Add to Wanted, or return the existing entry.

        Requesting the same game twice is a retry, not a second entry.
        `parts` (validated by the caller) replaces the package parts the entry
        wants; None leaves them as they are. The game alone is stored empty.
        `parts_if_new` is what an entry that does not exist yet asks for.
        Durable callers roll back the change if it cannot be saved.
        """
        stored = None if parts is None else ([] if tuple(parts) == ("base",) else list(parts))
        with self._lock:
            item = next((w for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), None)
            if item is not None and (stored is None or item.parts == stored):
                if durable:
                    self.save(raise_on_error=True)
                return item
            previous_parts = item.parts if item is not None else None
            if stored is None:
                stored = list(parts_if_new or [])
            if item is None:
                item = WantedItem(game=game, platform=platform, monitored=monitored,
                                  parts=stored)
                self.wanted.append(item)
            else:
                item.parts = stored
            if durable:
                try:
                    self.save(raise_on_error=True)
                except OSError:
                    if previous_parts is None:
                        self.wanted.remove(item)
                    else:
                        item.parts = previous_parts
                    raise
                return item
        self.save()
        return item

    def wants(self, game: str, platform: str) -> bool:
        """Whether a game is on Wanted for a platform."""
        with self._lock:
            return any(w.game.lower() == game.lower() and w.platform == platform for w in self.wanted)

    def settle_parts(self, game: str, platform: str, missing, monitored: bool = True) -> None:
        """Leave exactly the `missing` package parts of a game on Wanted, in one change.

        Nothing missing drops the entry; otherwise the entry (re-added when an
        import already fulfilled it, keeping its `monitored` choice) asks for
        just those parts.
        """
        stored = [] if tuple(missing) == ("base",) else list(missing)
        with self._lock:
            item = next((w for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), None)
            if not missing:
                if item is None:
                    return
                self.wanted.remove(item)
            elif item is None:
                self.wanted.append(WantedItem(game=game, platform=platform, parts=stored,
                                              monitored=monitored))
            else:
                item.parts = stored
        self.save()

    def set_preferred_group(self, game: str, platform: str, group: str) -> bool:
        """Favour releases by `group` for one Wanted entry; "" clears it.

        False if the entry is not on Wanted.
        """
        with self._lock:
            for item in self.wanted:
                if item.game.lower() == game.lower() and item.platform == platform:
                    item.preferred_group = group
                    break
            else:
                return False
        self.save()
        return True

    def set_required_hashes(self, game: str, platform: str, hashes: list[str]) -> bool:
        """Accept only downloads with one of these RetroAchievements hashes; [] clears it.

        False if the entry is not on Wanted. Clearing them also cancels a
        replacement: a file is replaced only by a download that passed the
        hash check. A multi-disc set's hashes are its discs': any other list
        raises ValueError, since the set would still want the old discs
        (choose the set again on the repairs page instead).
        """
        with self._lock:
            for item in self.wanted:
                if item.game.lower() == game.lower() and item.platform == platform:
                    discs = [d.get("hash") for d in (item.disc_set or {}).get("discs") or ()]
                    if hashes and discs and sorted(hashes) != sorted(discs):
                        raise ValueError("these hashes are not the multi-disc set's; choose the set "
                                         "again on the repairs page to change it")
                    item.required_hashes = list(hashes)
                    if not hashes:
                        item.replaces = ""
                        item.release_names = []
                        item.base_hashes = []
                        item.disc_set = {}
                    break
            else:
                return False
        self.save()
        return True

    def request_replacement(self, game: str, platform: str, replaces: str,
                            hashes: list[str], *, names: list[str] | None = None,
                            bases: list[str] | None = None,
                            disc_set: dict | None = None) -> WantedItem:
        """Want a game again to replace `replaces` with a download that has one of `hashes`.

        `names` are release names its search tries first; `bases` are clean
        bases a download may be patched from; `disc_set` is the multi-disc set
        that replaces a folder (see `WantedItem.disc_set`). Adds the Wanted
        entry if needed, and sets them all in one save.
        """
        if not hashes or not replaces:
            raise ValueError("a replacement needs the file and required hashes")
        with self._lock:
            item = next((w for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), None)
            if item is None:
                item = WantedItem(game=game, platform=platform)
                self.wanted.append(item)
            item.required_hashes = list(hashes)
            item.replaces = str(replaces)
            item.release_names = list(names or [])
            item.base_hashes = [h for h in (bases or []) if h not in hashes]
            item.disc_set = dict(disc_set or {})
            if disc_set:
                item.monitored = True
        self.save()
        return item

    def disc_set(self, game: str, platform: str) -> dict:
        """The multi-disc set a replacement request files, or {} (a copy)."""
        with self._lock:
            found = next((w.disc_set for w in self.wanted
                          if w.game.lower() == game.lower() and w.platform == platform
                          and w.required_hashes), {})
            return copy.deepcopy(found) if found else {}

    def update_disc_set(self, game: str, platform: str, disc_set: dict, names: list[str]) -> bool:
        """Record a set request's held discs and the release names still to search for.

        Only while the stored request is still the one `disc_set` was read
        from (its `request`): False when it changed meanwhile, so a snapshot
        taken before a long hash never overwrites a newer repair's choice.
        """
        with self._lock:
            item = next((w for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform
                         and w.disc_set), None)
            if item is None or item.disc_set.get("request") != disc_set.get("request"):
                return False
            item.disc_set = dict(disc_set)
            item.release_names = list(names)
        self.save()
        return True

    def finish_disc_set(self, game: str, platform: str, request: str) -> bool:
        """Drop a set request from Wanted once its set is filed, only if it is still that request."""
        with self._lock:
            before = len(self.wanted)
            self.wanted = [w for w in self.wanted
                           if not (w.game.lower() == game.lower() and w.platform == platform
                                   and w.disc_set.get("request") == request)]
            changed = len(self.wanted) != before
        if changed:
            self.save()
        return changed

    def release_names(self, game: str, platform: str) -> list[str]:
        """The release names a Wanted entry's search tries first, or []."""
        with self._lock:
            return next((list(w.release_names) for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), [])

    def base_hashes(self, game: str, platform: str) -> list[str]:
        """The clean bases a Wanted entry's download may be patched from, or []."""
        with self._lock:
            return next((list(w.base_hashes) for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform
                         and w.required_hashes), [])

    def replaces(self, game: str, platform: str) -> str:
        """The library file a Wanted entry replaces, or ""."""
        with self._lock:
            return next((w.replaces for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), "")

    def required_hashes(self, game: str, platform: str) -> list[str]:
        """The RetroAchievements hashes a Wanted entry requires, or []."""
        with self._lock:
            return next((list(w.required_hashes) for w in self.wanted
                         if w.game.lower() == game.lower() and w.platform == platform), [])

    def preferred_group(self, game: str, platform: str) -> str:
        """The release group a Wanted entry favours, or ""."""
        with self._lock:
            for item in self.wanted:
                if item.game.lower() == game.lower() and item.platform == platform:
                    return item.preferred_group or ""
        return ""

    def set_monitored(self, game: str, platform: str, monitored: bool) -> bool:
        """Turn watching on or off for one Wanted entry; False if it is not there."""
        with self._lock:
            for item in self.wanted:
                if item.game.lower() == game.lower() and item.platform == platform:
                    item.monitored = bool(monitored)
                    break
            else:
                return False
        self.save()
        return True

    def fulfil(self, game: str, platform: str) -> bool:
        """Drop something from Wanted once it has actually arrived."""
        with self._lock:
            before = len(self.wanted)
            self.wanted = [
                w for w in self.wanted
                if not (w.game.lower() == game.lower() and w.platform == platform)
            ]
            changed = len(self.wanted) != before
        if changed:
            self.save()
        return changed

    def unwant(self, game: str, platform: str) -> bool:
        """Drop a request nobody wants any more.

        The same removal `fulfil` performs, deliberately kept apart from it:
        fulfil means "this arrived", and the two are not the same event to
        anybody reading History later. Without this the only way off the
        Wanted list was an import, so a misspelled request cost an indexer
        search on every missing sweep and every RSS pass, forever, for a game
        that does not exist.
        """
        return self.fulfil(game, platform)

    def unwant_many(self, targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Drop multiple Wanted/Wishlist entries atomically with a single save."""
        keys = {
            (str(game or "").strip().lower(), str(platform or "").strip())
            for game, platform in targets
            if str(game or "").strip()
        }
        if not keys:
            return []
        with self._lock:
            kept = []
            removed: list[tuple[str, str]] = []
            for w in self.wanted:
                pair = (w.game.lower(), (w.platform or "").strip())
                if pair in keys:
                    removed.append((w.game, w.platform))
                else:
                    kept.append(w)
            if removed:
                self.wanted = kept
        if removed:
            self.save()
        return removed

    def missing(self) -> list[dict]:
        with self._lock:
            return [asdict(w) for w in self.wanted]

    def note_failure(self, game: str, platform: str, reason: str) -> None:
        with self._lock:
            self._count_wanted_attempt(game, platform, reason)
        self.save()

    def _count_wanted_attempt(self, game: str, platform: str, reason: str) -> None:
        """Count one failed attempt on the game's Wanted entry; the caller holds the lock."""
        for item in self.wanted:
            if item.game.lower() == game.lower() and item.platform == platform:
                item.attempts += 1
                item.last_error = reason
                break

    def mark_searched(self, game: str, platform: str) -> None:
        """Stamp when an automatic search ran, whatever it found.

        Separate from note_failure on purpose: the backoff clock starts when
        a search RUNS. Stamping only failures would make an item whose search
        crashed mid-way immediately eligible again, which is a retry storm
        with extra steps.
        """
        with self._lock:
            for item in self.wanted:
                if item.game.lower() == game.lower() and item.platform == platform:
                    item.searched_at = now_iso()
                    break
        self.save()

    # -- queue (Activity) ---------------------------------------------------

    def enqueue(self, item: QueueItem) -> QueueItem:
        """Add one row to the queue and write it down."""
        with self._lock:
            self.queue.append(item)
            self._trim_queue_locked()
        self.save()
        return item

    def enqueue_search_failure(self, item: QueueItem) -> QueueItem:
        """Record a search that found nothing usable, replacing the last one.

        Every attempt is already an Event in History. The queue says where a
        game stands now, so a second "no usable release" row for the same
        request is a duplicate, not news: it replaces the old one.
        """
        def same(row: QueueItem) -> bool:
            return (row.state == "failed" and not row.release
                    and row.platform == item.platform
                    and row.game.casefold() == item.game.casefold()
                    and row.external_request_id == item.external_request_id)

        with self._lock:
            # In the old row's place and under its id, so an action sent from
            # a page drawn before this one still finds the game's row.
            at = next((i for i, row in enumerate(self.queue) if same(row)), None)
            if at is None:
                self.queue.append(item)
            else:
                item.id = self.queue[at].id
                self.queue[at] = item
                self.queue[at + 1:] = [row for row in self.queue[at + 1:] if not same(row)]
            self._trim_queue_locked()
        self.save()
        return item

    def queue_row(self, row_id: str = "", index: int = -1) -> QueueItem | None:
        """The row with this id or, for a caller that sent no id, at this position.

        An id that is gone finds nothing. It never falls back to the position,
        which by then may be another row's.
        """
        with self._lock:
            if row_id:
                return next((row for row in self.queue if row.id == row_id), None)
            return self.queue[index] if 0 <= index < len(self.queue) else None

    def remove_queue_rows(self, unwanted) -> int:
        """Drop every queue row `unwanted(row)` is true for; return how many went.

        Read and replaced under one lock. Filtering a copy and handing it to
        `set_queue` lost any row a grab added in between, and a finished
        download with no row is never imported.
        """
        with self._lock:
            kept = [row for row in self.queue if not unwanted(row)]
            removed = len(self.queue) - len(kept)
            if removed:
                self.queue = kept
        if removed:
            self.save()
        return removed

    def set_queue(self, items) -> None:
        """Replace the whole queue. To drop rows, use `remove_queue_rows`."""
        with self._lock:
            self.queue = list(items)
        self.save()

    def queue_rows(self) -> list[dict]:
        with self._lock:
            return [asdict(q) for q in self.queue]

    # -- per-game shelf state ------------------------------------------------
    #
    # What Questarr tracks per game -- playing / completed / shelved, a
    # rating, a note -- and the two states it also has that ROMarr derives
    # instead of storing: "wanted" IS the wanted list, and "owned" is the
    # library. Storing either would create a second copy that drifts.

    #: The statuses a person can set. Empty string clears.
    GAME_STATUSES = ("playing", "completed", "shelved")

    @staticmethod
    def _meta_key(platform: str, game: str) -> str:
        return f"{platform}/{game.strip().lower()}"

    def set_game_meta(self, platform: str, game: str, *, status=None,
                      rating=None, notes=None, preferred_version=None,
                      additional_titles=None) -> dict:
        """Update the fields that were sent and leave the rest alone.

        `None` means "not in this request"; empty string (or 0, or an empty
        list) means "clear it". `additional_titles` is the operator's own
        list of other names for the game (#744), already validated by the
        caller; search and release matching try them as aliases. A record with nothing left in it is removed entirely so
        the file does not fill with empty husks of games somebody once rated.
        """
        key = self._meta_key(platform, game)
        with self._lock:
            table = self.settings.setdefault("game_meta", {})
            row = dict(table.get(key) or {})
            if status is not None:
                status = str(status).strip().lower()
                if status and status not in self.GAME_STATUSES:
                    raise ValueError(
                        f"unknown status {status!r}; one of "
                        f"{', '.join(self.GAME_STATUSES)} or empty to clear")
                row["status"] = status
            if rating is not None:
                rating = int(rating)
                if not 0 <= rating <= 10:
                    raise ValueError("rating is 0-10, where 0 clears it")
                row["rating"] = rating
            if notes is not None:
                row["notes"] = str(notes)
            if preferred_version is not None:
                # A library can be renamed. Keep the stable ID when present
                # and accept old references written with just source and id.
                if not isinstance(preferred_version, dict):
                    raise ValueError("preferred_version is {source, id, library_id?} or {}")
                pick = {k: str(preferred_version.get(k) or "")
                        for k in ("source", "id")}
                if library_id := preferred_version.get("library_id"):
                    pick["library_id"] = str(library_id)
                if any(len(v) > 4096 for v in pick.values()):
                    raise ValueError("preferred_version values are at most 4096 characters")
                row["preferred_version"] = pick if pick["id"] else {}
            if additional_titles is not None:
                if not isinstance(additional_titles, list) or not all(
                        isinstance(t, str) for t in additional_titles):
                    raise ValueError("additional_titles is a list of strings")
                row["additional_titles"] = [t for t in additional_titles if t.strip()]
            fields = {k: v for k, v in row.items()
                      if k in ("status", "rating", "notes", "identity", "preferred_version",
                               "additional_titles")
                      and v not in ("", 0, None, {}, [])}
            if fields:
                row = {**fields, "game": game, "platform": platform}
                table[key] = row
            else:
                # Nothing left worth keeping: remove the record entirely so
                # the file does not fill with empty husks of games somebody
                # once rated.
                row = {}
                table.pop(key, None)
        self.save()
        return dict(row)

    def set_game_identity(self, platform: str, game: str, identity: dict, *,
                          fill_only: bool = False) -> None:
        """What the metadata providers said a verified import is (#247).

        Kept beside the operator's own status, rating and notes, under its
        own key so a provider's rating never overwrites theirs.
        """
        key = self._meta_key(platform, game)
        with self._lock:
            table = self.settings.setdefault("game_meta", {})
            row = dict(table.get(key) or {})
            merged = dict(identity)
            if fill_only:
                # A catalogue pick fills blanks but cannot replace trusted metadata.
                current = row.get("identity") or {}
                merged = {**current, **{k: v for k, v in merged.items()
                                       if v and not current.get(k)}}
            elif not merged.get("alternative_titles"):
                # A provider without other names keeps those already learned (#744).
                kept = (row.get("identity") or {}).get("alternative_titles")
                if kept:
                    merged["alternative_titles"] = kept
            row.update({"identity": merged, "game": row.get("game") or game,
                        "platform": row.get("platform") or platform})
            table[key] = row
        self.save()

    def merge_scrape_identity(self, platform: str, title: str, stem: str,
                              identity: dict, fields: list[str]) -> dict:
        """Fill requested media without replacing an identity saved during lookup."""
        with self._lock:
            table = self.settings.setdefault("game_meta", {})
            for name in dict.fromkeys((title, stem)):
                if not name:
                    continue
                row = table.get(self._meta_key(platform, name)) or {}
                current = row.get("identity") or {}
                if current.get("title") or current.get("cover_url"):
                    merged = dict(current)
                    merged.update({field: identity[field] for field in fields
                                   if identity.get(field) and not current.get(field)})
                    if merged == current:
                        return merged
                    break
            else:
                name, merged = title, dict(identity)
                # Keep alternative titles a wanted game already learned (#744).
                extras = ((table.get(self._meta_key(platform, name)) or {})
                          .get("identity") or {}).get("alternative_titles")
                if extras and not merged.get("alternative_titles"):
                    merged["alternative_titles"] = extras
            key = self._meta_key(platform, name)
            row = dict(table.get(key) or {})
            row.update({"identity": merged, "game": row.get("game") or name,
                        "platform": row.get("platform") or platform})
            table[key] = row
        self.save()
        return dict(merged)

    def merge_cover_identity(self, platform: str, keys, identity: dict, *,
                             allow_title_only: bool = False) -> bool:
        """Store a looked-up identity for a game, never over a better one.

        For each key: no identity yet, store `identity`; an identity with no
        cover, add only its `cover_url` (what an earlier lookup or import
        said stays); an identity with a cover, leave it alone. Checked and
        written under one lock, so a hash-verified identity that an import
        stores meanwhile is never replaced by this title guess. One save.
        Returns whether anything changed.
        """
        url = str(identity.get("cover_url") or "")
        if not url and not (allow_title_only and identity.get("title")):
            return False
        changed = False
        with self._lock:
            table = self.settings.setdefault("game_meta", {})
            for game in dict.fromkeys(k for k in keys if k):
                key = self._meta_key(platform, game)
                row = dict(table.get(key) or {})
                current = dict(row.get("identity") or {})
                # An identity holding only extras (the alternative titles a
                # wanted game learned, #744) is not a lookup answer yet: the
                # looked-up identity fills it and the extras are kept.
                named = bool(current.get("title") or current.get("cover_url"))
                if current.get("cover_url") or (named and not url):
                    continue
                row["identity"] = ({**current, "cover_url": url} if named
                                   else {**current, **identity})
                row.setdefault("game", game)
                row.setdefault("platform", platform)
                table[key] = row
                changed = True
        if changed:
            self.save()
        return changed

    def cover_budget(self) -> dict:
        with self._lock:
            row = self.settings.get("_cover_budget")
            return dict(row) if isinstance(row, dict) else {}

    def set_cover_budget(self, day: int, spent: int, until: float, *, reserve: bool) -> None:
        """Reserve before provider I/O; settle exact usage with the batched miss save."""
        with self._lock:
            self.settings["_cover_budget"] = {"day": day, "spent": spent, "until": until}
            if reserve:
                self.save(raise_on_error=True)

    def cover_lookup(self, platform: str, game: str) -> dict:
        """When a provider last answered "no cover" for this game, and to what.

        `{"checked": <unix time>, "term": <search term>}`, or `{}` when never.
        Kept apart from `game_meta`, which holds only what a provider found,
        so a miss is remembered across restarts without inventing an identity.
        """
        with self._lock:
            row = (self.settings.get("cover_lookups") or {}).get(self._meta_key(platform, game))
        return dict(row) if isinstance(row, dict) else {}

    def note_cover_miss(self, platform: str, game: str, when: float, term: str,
                        revision: int = 0, *, launchbox_generation: str = "") -> None:
        """Remember a provider's "no cover" in memory; `save` writes it.

        `revision` is the identification logic that missed, so a build that
        identifies better asks again. Not saved here: a lookup worker can
        record a miss a second, and each save writes the whole state file.
        The worker saves once per batch.
        """
        with self._lock:
            table = self.settings.setdefault("cover_lookups", {})
            row = {"checked": round(float(when), 1), "term": str(term or ""), "revision": int(revision)}
            if launchbox_generation:
                row["launchbox_generation"] = launchbox_generation
            table[self._meta_key(platform, game)] = row

    def prune_cover_misses(self, older_than: float) -> int:
        """Forget misses checked before `older_than`; they would be re-asked anyway."""
        with self._lock:
            table = self.settings.get("cover_lookups") or {}
            stale = [k for k, v in table.items()
                     if not isinstance(v, dict) or float(v.get("checked") or 0) < older_than]
            for key in stale:
                table.pop(key, None)
        return len(stale)

    def game_meta(self, platform: str, game: str) -> dict:
        with self._lock:
            return dict((self.settings.get("game_meta") or {})
                        .get(self._meta_key(platform, game)) or {})

    def game_identities(self) -> dict[str, dict]:
        """Every stored provider identity, by `_meta_key`, read once.

        For a whole-library pass: one lock and one copy, not one per game.
        """
        with self._lock:
            return {key: dict(row["identity"])
                    for key, row in (self.settings.get("game_meta") or {}).items()
                    if isinstance(row, dict) and isinstance(row.get("identity"), dict)}

    def roulette(self, statuses=("shelved",), platform: str = "",
                 rng=None) -> dict | None:
        """One game picked at random from the shelf, or None if nothing fits.

        Backlog roulette (Questarr 1.5 shipped it; credited in the README):
        the answer to "what do I play next" for somebody whose shelf is too
        long to choose from. Only statuses the shelf actually stores are
        accepted, so a typo is an error rather than an empty draw.
        """
        import random
        wanted = tuple(s.strip().lower() for s in statuses if s and s.strip())
        bad = [s for s in wanted if s not in self.GAME_STATUSES]
        if bad or not wanted:
            raise ValueError(
                f"unknown status {', '.join(bad) or '(none)'}; one of "
                f"{', '.join(self.GAME_STATUSES)}")
        pool = [row for row in self.all_game_meta()
                if row.get("status") in wanted
                and (not platform or row.get("platform") == platform)]
        if not pool:
            return None
        pool.sort(key=lambda r: (r.get("platform", ""), r.get("game", "")))
        return dict((rng or random).choice(pool))

    def all_game_meta(self) -> list[dict]:
        with self._lock:
            return [dict(v) for v in (self.settings.get("game_meta") or {}).values()]

    # -- settings ----------------------------------------------------------

    # -- collections (download clients, indexers) --------------------------

    def _collection(self, key: str) -> list[dict]:
        return self.settings.setdefault(key, [])

    def list_items(self, key: str) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self._collection(key)]

    def coalesce_hub_clients(self) -> int:
        """Combine ROM Hub rows that use the same staging ledger."""
        with self._lock:
            clients = self._collection("download_clients")
            paths: dict[str, list[dict]] = {}
            for client in clients:
                if str(client.get("type") or "").lower() != "hub" or not client.get("id"):
                    continue
                path = str(client.get("save_path") or "")
                paths.setdefault(path, []).append(client)

            aliases = {}
            for group in paths.values():
                if len(group) < 2:
                    continue
                keep = next((row for row in group if row.get("enable", True)), group[0])
                aliases.update({row["id"]: keep["id"] for row in group if row is not keep})
            if not aliases:
                return 0

            key = "download_clients"
            reassigned = [(job, job.download_client) for job in self.queue
                          if job.download_client in aliases]
            self.settings[key] = [row for row in clients if row.get("id") not in aliases]
            for job, previous in reassigned:
                job.download_client = aliases[previous]
            try:
                self.save(raise_on_error=True)
            except OSError:
                self.settings[key] = clients
                for job, previous in reassigned:
                    job.download_client = previous
                raise
            return len(aliases)

    def get_item(self, key: str, item_id: str) -> dict | None:
        with self._lock:
            for item in self._collection(key):
                if str(item.get("id")) == str(item_id):
                    return dict(item)
        return None

    def put_item(self, key: str, item: dict, *, require_persist: bool = False) -> dict:
        """Add or replace one entry, rolling back a failed durable write."""
        import uuid
        with self._lock:
            items = self._collection(key)
            previous = copy.deepcopy(items) if require_persist else None
            if item.get("id"):
                for i, existing in enumerate(items):
                    if str(existing.get("id")) == str(item["id"]):
                        items[i] = item
                        break
                else:
                    items.append(item)
            else:
                item["id"] = uuid.uuid4().hex[:12]
                items.append(item)
            out = dict(item)
            if require_persist:
                try:
                    self.save(raise_on_error=True)
                except Exception:
                    items[:] = previous
                    raise
        if not require_persist:
            self.save()
        return out

    def replace_list_sync(self, previous: dict, item: dict,
                          pending: Iterable[tuple[str, str]] = ()) -> bool:
        """Publish a list snapshot and its Wanted additions in one state write."""
        with self._lock:
            if self.get_item("import_lists", previous.get("id")) != previous:
                return False
            known = {(row.game.lower(), row.platform) for row in self.wanted}
            before = len(self.wanted)
            for game, platform in pending:
                if (game.lower(), platform) not in known:
                    self.wanted.append(WantedItem(game=game, platform=platform))
                    known.add((game.lower(), platform))
            try:
                self.put_item("import_lists", item, require_persist=True)
            except Exception:
                del self.wanted[before:]
                raise
            return True

    def delete_item(self, key: str, item_id: str, *, require_persist: bool = False) -> bool:
        with self._lock:
            items = self._collection(key)
            remaining = [i for i in items if str(i.get("id")) != str(item_id)]
            if len(remaining) == len(items):
                return False
            self.settings[key] = remaining
            if require_persist:
                try:
                    self.save(raise_on_error=True)
                except Exception:
                    self.settings[key] = items
                    raise
        if not require_persist:
            self.save()
        return True

    def _invalidate_update_check_if_channel_changed(self, settings: dict[str, Any]) -> None:
        """Require a new comparison when the saved update channel changes."""
        if ("update_channel" in settings
                and str(settings["update_channel"] or "stable").lower()
                != str(self.settings.get("update_channel") or "stable").lower()):
            self.settings.pop("_update_checked_channel", None)

    def restore_settings(self, settings: dict[str, Any]) -> None:
        """Restore config with the same update-toggle rules as General settings."""
        _validate_update_toggles(settings)
        _validate_retroachievements_criteria(settings)
        settings = _retroachievements_switch(settings)
        with self._lock:
            previous = self.settings.copy()
            self._invalidate_update_check_if_channel_changed(settings)
            self.settings.update(settings)
            try:
                self.save(raise_on_error=True)
            except OSError:
                self.settings.clear()
                self.settings.update(previous)
                raise

    def settings_snapshot(self, *keys: str) -> dict[str, Any]:
        """Copy selected keys together after any in-flight state write finishes."""
        with self._lock:
            return {key: copy.deepcopy(self.settings[key]) for key in keys if key in self.settings}

    def save_send_to_settings(self, slug: str, entry: dict[str, Any]) -> None:
        """Persist one registry-validated Send To target, not a public settings patch."""
        from .state_crypto import StateCryptoError

        with self._lock:
            present = "send_to" in self.settings
            current = self.settings.get("send_to")
            table = dict(current) if isinstance(current, dict) else {}
            table[slug] = copy.deepcopy(entry)
            self.settings["send_to"] = table
            try:
                self.save(raise_on_error=True)
            except StateWriteUncertain:
                # Replacement already happened. Keep reads consistent with the
                # visible disk state and let the caller report uncertain durability.
                raise
            except (OSError, StateCryptoError):
                if present:
                    self.settings["send_to"] = current
                else:
                    self.settings.pop("send_to", None)
                raise

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Apply a partial settings update.

        Unknown keys are dropped rather than stored: a typo in a PUT should not
        silently become permanent state that nothing ever reads.
        """
        _validate_update_toggles(patch)
        _validate_retroachievements_criteria(patch)
        patch = _retroachievements_switch(patch)
        # Validate before changing any settings: a rejected mapping must not
        # commit unrelated fields from the same API request.
        mapping = (validate_dat_catalog_platforms(patch["dat_catalog_platforms"])
                   if "dat_catalog_platforms" in patch else None)
        if "flaresolverr_url" in patch:
            from urllib.parse import urlsplit
            raw_solver = str(patch["flaresolverr_url"] or "").strip().rstrip("/")
            if raw_solver:
                parts = urlsplit(raw_solver)
                if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
                    raise ValueError("FlareSolverr URL must start with http:// or https://")
            patch = dict(patch, flaresolverr_url=raw_solver)
        if "romm_public_url" in patch:
            from urllib.parse import urlsplit
            value = patch["romm_public_url"]
            if not isinstance(value, str):
                raise ValueError("RomM public URL must be text")
            value = value.strip()
            try:
                parts = urlsplit(value)
                if parts.port == 0:
                    raise ValueError("Port must be positive")
            except ValueError as exc:
                raise ValueError("Invalid RomM public URL") from exc
            if value and (parts.scheme not in ("http", "https") or not parts.hostname
                          or parts.username is not None or parts.password is not None
                          or parts.query or parts.fragment or any(ch.isspace() for ch in value)):
                raise ValueError("RomM public URL must be an HTTP(S) address without credentials, query or fragment")
            patch = dict(patch, romm_public_url=value)
        for key, minimum in (("stalled_timeout_minutes", 0),
                             ("collection_batch_interval_minutes", 1)):
            if key in patch and (type(patch[key]) is not int or patch[key] < minimum
                                 or patch[key] > 2_147_483_647):
                raise ValueError(f"{key} must be a whole number of minutes from {minimum} to 2147483647")
        for key in ("compress_switch_imports", "compress_switch_xci", "auto_clear_failed_queue",
                    "decompress_switch_imports", "unpack_pc_repacks",
                    "blocklist_failed_downloads"):
            if key in patch and not isinstance(patch[key], bool):
                raise ValueError(f"{key} must be true or false")
        compress_on = patch.get("compress_switch_imports",
                                self.settings.get("compress_switch_imports")) is True
        decompress_on = patch.get("decompress_switch_imports",
                                  self.settings.get("decompress_switch_imports")) is True
        if compress_on and decompress_on:
            raise ValueError("Switch imports can be compressed to NSZ or decompressed to NSP, "
                             "not both; turn one of them off")
        if "switch_keys_path" in patch:
            keys_path = patch["switch_keys_path"]
            if keys_path is None:
                keys_path = ""
            if not isinstance(keys_path, str) or len(keys_path) > 4096 or "\0" in keys_path:
                raise ValueError("switch_keys_path must be a path")
            patch = dict(patch, switch_keys_path=keys_path.strip())
        if "nsz_compression" in patch:
            from .switch_compress import parse_compression
            patch = dict(patch, nsz_compression=parse_compression(patch["nsz_compression"]))
        if "plugin_hosts" in patch:
            from .catalogue import parse_hosts
            patch = dict(patch, plugin_hosts=", ".join(parse_hosts(patch["plugin_hosts"])))
        if "max_queue" in patch:
            patch = dict(patch, max_queue=self.parse_max_queue(patch["max_queue"]))
        if "auto_clear_imported_queue_hours" in patch:
            raw_hours = patch["auto_clear_imported_queue_hours"]
            try:
                hours = int(raw_hours if raw_hours not in (None, "") else 0)
            except (TypeError, ValueError):
                raise ValueError("auto_clear_imported_queue_hours must be a whole number of hours") from None
            if not 0 <= hours <= 8760:
                raise ValueError("auto_clear_imported_queue_hours must be between 0 and 8760")
            patch = dict(patch, auto_clear_imported_queue_hours=hours)
        if "platform_sources" in patch:
            raw_sources = patch["platform_sources"]
            if raw_sources is None:
                raw_sources = {}
            if not isinstance(raw_sources, dict):
                raise ValueError("platform_sources must be a mapping of platform slug to list of source IDs")
            cleaned: dict[str, list[str]] = {}
            for slug, entries in raw_sources.items():
                key = str(slug or "").strip().lower()
                if not key or len(key) > 64:
                    continue
                if isinstance(entries, str):
                    entries = [s.strip() for s in entries.split(",") if s.strip()]
                if not isinstance(entries, (list, tuple)):
                    raise ValueError(f"platform_sources[{key!r}] must be a list of source IDs")
                items = list(dict.fromkeys(
                    str(s or "").strip().lower() for s in entries if str(s or "").strip()
                ))
                if items:
                    cleaned[key] = items
            patch = dict(patch, platform_sources=cleaned)
        if "ui_language" in patch:
            from . import i18n
            value = str(patch["ui_language"] or "").strip().lower()
            if not i18n.valid_setting(value):
                raise ValueError("ui_language must be one of: "
                                 + ", ".join(i18n.languages()) + " (or empty)")
            patch = dict(patch, ui_language=value)
        if "lancache_prefill_mode" in patch:
            from .lancache import parse_mode
            patch = dict(patch, lancache_prefill_mode=parse_mode(patch["lancache_prefill_mode"]))
        if "lancache_prefill_os" in patch:
            from .lancache import OS_CHOICES
            system = str(patch["lancache_prefill_os"] or "windows").strip().lower()
            if system not in OS_CHOICES:
                raise ValueError("lancache_prefill_os must be one of: " + ", ".join(OS_CHOICES))
            patch = dict(patch, lancache_prefill_os=system)
        for key, prov in (
            ("lancache_steam_prefill", "steam"),
            ("lancache_epic_prefill", "epic"),
            ("lancache_battlenet_prefill", "battlenet"),
        ):
            if key in patch:
                path = str(patch[key] or "").strip()
                if path:
                    from .lancache import validate_program
                    validate_program(path, prov)
                patch = dict(patch, **{key: path})
        if "nexus_mods_api_key" in patch:
            key = str(patch["nexus_mods_api_key"] or "").strip()
            if len(key) > 512 or any(c.isspace() or not c.isprintable() for c in key):
                raise ValueError("nexus_mods_api_key must be the API key from your Nexus Mods account")
            patch = dict(patch, nexus_mods_api_key=key)
        if "lancache_address" in patch:
            from .lancache import parse_address
            patch = dict(patch, lancache_address=parse_address(patch["lancache_address"]))
        if "lancache_prefill_interval_hours" in patch:
            raw_hrs = patch["lancache_prefill_interval_hours"]
            if raw_hrs in (None, ""):
                hrs = 0
            elif isinstance(raw_hrs, bool):
                raise ValueError("lancache_prefill_interval_hours must be an integer")
            elif isinstance(raw_hrs, float):
                if not raw_hrs.is_integer():
                    raise ValueError("lancache_prefill_interval_hours must be a whole integer")
                hrs = int(raw_hrs)
            else:
                try:
                    hrs = int(str(raw_hrs).strip())
                except (TypeError, ValueError) as exc:
                    raise ValueError("lancache_prefill_interval_hours must be an integer") from exc
            if hrs < 0 or hrs > 168:
                raise ValueError("lancache_prefill_interval_hours must be between 0 and 168")
            patch = dict(patch, lancache_prefill_interval_hours=hrs)
        if "keep_update_versions" in patch:
            from .update_retention import parse_keep
            patch = dict(patch, keep_update_versions=parse_keep(patch["keep_update_versions"]))
        with self._lock:
            # No catalog provenance can be trusted without a selected DAT root.
            # Refuse the whole patch before changing memory or the saved file.
            if (mapping and not str(
                    patch.get("dat_path", self.settings.get("dat_path")) or ""
            ).strip()):
                raise ValueError("Select a DAT directory before saving catalog mappings")
            if ("dat_path" in patch
                    and str(patch["dat_path"] or "") != str(self.settings.get("dat_path") or "")
                    and (mapping if mapping is not None
                         else self.settings.get("dat_catalog_platforms") or {})):
                raise ValueError("Clear DAT catalog mappings before changing the DAT directory")
            durable = self.database is not None or self.state_crypto is not None
            previous_settings = self.settings.copy() if durable else None
            previous_queue = self.queue
            self._invalidate_update_check_if_channel_changed(patch)
            for key, value in patch.items():
                if key in DEFAULT_SETTINGS:
                    self.settings[key] = mapping if key == "dat_catalog_platforms" else value
            if "max_queue" in patch:
                self._trim_queue_locked()
            if durable:
                # Do not tell the config caller a remote write worked unless it
                # committed. Hold the store lock until the write or rollback.
                try:
                    self.save(raise_on_error=True)
                except OSError:
                    self.settings.clear()
                    self.settings.update(previous_settings)
                    self.queue = previous_queue
                    raise
            out = dict(self.settings)
        if not durable:
            self.save()
        return out

    # -- Integration request identity ------------------------------------
    #
    # The integration surface (``/api/v1/integration/requests/*``) is the
    # contract external request systems speak. Each
    # request has a durable row in ``romarr.json`` keyed by the peer's
    # ``externalRequestId`` so a restart does not lose the binding, and the
    # store methods below are the single place that mutates it. The HTTP
    # layer reads and reports; it never writes status.

    MAX_INTEGRATION_REQUESTS = 500
    _INTEGRATION_TERMINAL = {"available", "failed", "cancelled"}

    def _row_for_integration(self, external_request_id: str) -> "SeerrRequest | None":
        with self._lock:
            for item in self.settings.get("integration_requests", []):
                if item.get("id") == external_request_id:
                    return item
        return None

    def get_seerr_request(self, external_request_id: str) -> "SeerrRequest | None":
        """Return the current ``SeerrRequest`` for ``external_request_id``.

        Rows are stored as dicts (they live inside a settings list so they
        round-trip through JSON); reconstitute on read so the HTTP layer
        sees a real dataclass with attribute access.
        """
        row = self._row_for_integration(external_request_id)
        if row is None:
            return None
        return SeerrRequest(
            external_request_id=row["id"],
            game=row.get("game", ""),
            name=row.get("name", row.get("game", "")),
            platform=row.get("platform", ""),
            catalog_provider=row.get("catalog_provider", ""),
            catalog_id=int(row.get("catalog_id", 0) or 0),
            platform_id=int(row.get("platform_id", 0) or 0),
            status=row.get("status", "accepted"),
            error=row.get("error", ""),
            assets=list(row.get("assets") or []),
            created_at=row.get("created_at", ""),
            updated_at=row.get("updated_at", ""),
        )

    def claim_seerr_request(self, row: "SeerrRequest") -> bool:
        """Insert ``row`` unless its id is already tracked; True iff inserted.

        The check and the insert share one lock hold, so of two concurrent
        POSTs carrying the same ``externalRequestId`` exactly one wins and
        runs the pipeline.
        """
        with self._lock:
            if self._row_for_integration(row.external_request_id) is not None:
                return False
            self.put_seerr_request(row)
            return True

    def put_seerr_request(self, row: "SeerrRequest") -> "SeerrRequest":
        """Insert or replace a row by ``external_request_id``.

        Bounded by ``MAX_INTEGRATION_REQUESTS``; when the ceiling is hit,
        the oldest terminal row (available / failed / cancelled) is the one
        that gives, in FIFO order, so a long-running peer's in-flight
        requests survive the eviction pass. The row is persisted before the
        lock is released.
        """
        from datetime import datetime, timezone
        with self._lock:
            items = self.settings.setdefault("integration_requests", [])
            target = next(
                (item["id"] for item in items if item.get("id") == row.external_request_id),
                None,
            )
            stored = {
                "id": row.external_request_id,
                "game": row.game,
                "name": row.name or row.game,
                "platform": row.platform,
                "catalog_provider": row.catalog_provider,
                "catalog_id": int(row.catalog_id or 0),
                "platform_id": int(row.platform_id or 0),
                "status": row.status,
                "error": row.error,
                "assets": list(row.assets),
                "created_at": row.created_at or now_iso(),
                "updated_at": row.updated_at or now_iso(),
            }
            if target is None:
                items.append(stored)
                while (len(items) > self.MAX_INTEGRATION_REQUESTS
                       and any(i["status"] in self._INTEGRATION_TERMINAL
                               for i in items)):
                    for item in items:
                        if (item["status"] in self._INTEGRATION_TERMINAL
                                and len(items) > self.MAX_INTEGRATION_REQUESTS):
                            items.remove(item)
                            break
            else:
                for i, item in enumerate(items):
                    if item.get("id") == target:
                        items[i] = stored
                        break
        self.save()
        return row

    def update_seerr_request(self, external_request_id: str, *, status: str,
                              error: str = "",
                              assets: list[str] | None = None,
                              name: str = "",
                              game: str = "",
                              platform: str = "",
                              only_if_not_cancelled: bool = False) -> "SeerrRequest | None":
        """Update the row's status/error in place; persist before releasing lock.

        ``only_if_not_cancelled`` lets a dispatch pipeline that is racing a
        peer's cancel lose gracefully: the pipeline writes its progress, the
        cancel wins, and a subsequent status write that *would* flip a
        cancelled row back to ``searching`` is a no-op.
        """
        with self._lock:
            items = self.settings.setdefault("integration_requests", [])
            for item in items:
                if item.get("id") != external_request_id:
                    continue
                if only_if_not_cancelled and item.get("status") == "cancelled":
                    return self.get_seerr_request(external_request_id)
                # Any new status ends a wait for the Wanted backoff.
                item.pop(self.WAITING_FOR_BACKOFF, None)
                item["status"] = status
                item["error"] = error
                if assets is not None:
                    item["assets"] = assets
                if name:
                    item["name"] = name
                    item["game"] = item.get("game") or name
                if game:
                    item["game"] = game
                if platform:
                    item["platform"] = platform
                item["updated_at"] = now_iso()
                break
        self.save()
        return self.get_seerr_request(external_request_id)

    #: Key on an integration request whose dead download's replacement was
    #: left to the Wanted backoff: ``{"game": ..., "platform": ...}``. The
    #: next automatic grab for that game carries the request again.
    WAITING_FOR_BACKOFF = "waiting_for_backoff"

    def defer_seerr_request(self, external_request_id: str, game: str, platform: str,
                            error: str) -> bool:
        """Leave a request waiting for the game's Wanted backoff; True iff it now waits.

        The request stays ``searching`` (the peer contract has no other
        live status, and ``searching`` keeps cancel offered) with ``error``
        saying why nothing happens yet, and remembers the game and platform
        so the next automatic grab for them carries the request id, and that
        grab's progress and import reach the request. A cancelled or
        already available request is left as it is.
        """
        with self._lock:
            for item in self.settings.setdefault("integration_requests", []):
                if item.get("id") != external_request_id:
                    continue
                if item.get("status") in ("cancelled", "available"):
                    return False
                item["status"] = "searching"
                item["error"] = error
                item[self.WAITING_FOR_BACKOFF] = {"game": game, "platform": platform}
                item["updated_at"] = now_iso()
                break
            else:
                return False
        self.save()
        return True

    def waiting_seerr_requests(self, game: str, platform: str) -> list[str]:
        """Ids of requests waiting for this game's Wanted backoff, oldest first."""
        with self._lock:
            ids = []
            for item in self.settings.get("integration_requests", []):
                waiting = item.get(self.WAITING_FOR_BACKOFF)
                if (isinstance(waiting, dict) and item.get("status") == "searching"
                        and str(waiting.get("game", "")).lower() == game.lower()
                        and str(waiting.get("platform", "")) == platform):
                    ids.append(str(item.get("id", "")))
            return [i for i in ids if i]

    def mark_seerr_dispatching(self, external_request_id: str) -> bool:
        """Claim the handoff slot so the peer's cancel cannot race the add.

        Returns ``True`` iff the pipeline is allowed to proceed. The row is
        flipped to ``dispatching`` under the lock; a peer that cancels
        *during* the pipeline's queue add will see the row in
        ``dispatching`` state and receive an ``"active"`` result from
        ``cancel_seerr_request`` rather than a success, so the peer knows
        to retry once the release settles.

        The request's queue rows so far are remembered, by release id and
        time, as ``rows_before_handoff``: one request can hand off more than
        once (a refused NZB falls through to the next release), and recovery
        must not read an earlier attempt's row as this handoff's outcome, even
        after the newest of them was removed from the queue.
        """
        with self._lock:
            items = self.settings.setdefault("integration_requests", [])
            for item in items:
                if item.get("id") != external_request_id:
                    continue
                if item.get("status") == "cancelled":
                    return False
                item.pop(self.WAITING_FOR_BACKOFF, None)
                earlier = [q for q in self.queue
                           if q.external_request_id == external_request_id]
                item["status"] = "dispatching"
                item["error"] = ""
                item["updated_at"] = now_iso()
                item["rows_before_handoff"] = [[q.release_id, q.at] for q in earlier]
                break
            else:
                return False
        self.save()
        return True

    def restart_seerr_request(self, external_request_id: str) -> None:
        """Mark a request as searching again for a retry, unless it was cancelled.

        Its rows so far are remembered as `mark_seerr_dispatching` does, so
        `recover_seerr_dispatches` fails the request if ROMarr stops before
        the search ends. Otherwise the peer would wait on it for ever.
        """
        with self._lock:
            for item in self.settings.setdefault("integration_requests", []):
                if item.get("id") != external_request_id:
                    continue
                if item.get("status") == "cancelled":
                    return
                item.pop(self.WAITING_FOR_BACKOFF, None)
                item.update(status="searching", error="", updated_at=now_iso(),
                            rows_before_handoff=[[q.release_id, q.at] for q in self.queue
                                                 if q.external_request_id == external_request_id])
                break
            else:
                return
        self.save()

    def cancel_seerr_request(
        self, external_request_id: str, confirm_no_existing_download: bool = False
    ) -> str:
        """Cancel before dispatch, or require queue confirmation after recovery.

        Returns one of:

        * ``"cancelled"``  -- row was cancelled (now or previously); no download.
        * ``"missing"``    -- no row for this id; the peer should re-submit.
        * ``"available"``  -- the row's import is already verified in the library;
                             a cancel from the peer is too late, nothing to do.
        * ``"active"``     -- the row's release is still being searched /
                             imported; cancel is not offered while it is live.
        * ``"confirmation"`` -- the row is paused at a handoff-restart error
                             (the server died between queue add and client add)
                             and the peer has not yet confirmed there is no
                             pending download in the client. The HTTP layer
                             must re-call with ``confirm_no_existing_download``
                             once the operator has checked.
        """
        with self._lock:
            items = self.settings.setdefault("integration_requests", [])
            for item in items:
                if item.get("id") != external_request_id:
                    continue
                status = item.get("status", "")
                error = item.get("error", "")
                if status == "cancelled":
                    return "cancelled"
                if status == "available":
                    return "available"
                if (error.startswith("The server restarted during download handoff.")
                        and not confirm_no_existing_download):
                    return "confirmation"
                queue = [q for q in self.queue if q.external_request_id == external_request_id]
                if any(q.state == "imported" for q in queue):
                    return "available"
                if status in ("dispatching", "downloading") or any(
                        q.state in ("queued", "grabbed", "import-review") for q in queue):
                    return "active"
                item["status"] = "cancelled"
                item["error"] = ""
                item.pop(self.WAITING_FOR_BACKOFF, None)
                item["updated_at"] = now_iso()
                break
            else:
                return "missing"
        self.save()
        return "cancelled"

    def recover_seerr_dispatches(self) -> None:
        """Reconcile rows that were ``dispatching`` when the server died.

        The dispatch pipeline writes the queue row and flips status; if the
        process is killed in that window the row is stuck at ``dispatching``.
        On startup, look up each such row's queue state and move it to the
        truth that already happened:

        * latest ``grabbed``     -> ``downloading`` (the client had it).
        * latest ``imported``    -> ``available`` (the import verified).
        * latest ``failed``      -> ``failed`` with the import detail.
        * no row / no signal     -> ``failed`` with the handoff-restart
                                     error so the peer can confirm and retry.

        A ``searching`` row that was dispatched before (it has
        ``rows_before_handoff``) is between a refused release and the next:
        nothing resumes it after a restart. It fails with its refused
        attempt's detail, or with "nothing was handed off" when that attempt
        left no queue row, and the refusal counts one Wanted attempt, as
        `request` would have counted it.

        Called once at startup, before the request handler begins serving.
        """
        changed = False
        with self._lock:
            items = self.settings.get("integration_requests", [])
            for item in items:
                status = item.get("status")
                if not (status == "dispatching"
                        or (status == "searching" and "rows_before_handoff" in item)):
                    continue
                if status == "searching" and item.get(self.WAITING_FOR_BACKOFF):
                    # Waiting for the Wanted search, which survives the
                    # restart and still answers this request.
                    continue
                # Rows an earlier attempt left are not this handoff's outcome.
                before = item.get("rows_before_handoff") or []
                rows = [q for q in self.queue
                        if q.external_request_id == item.get("id")
                        and [q.release_id, q.at] not in before]
                latest = rows[-1] if rows else None
                if latest and latest.state == "grabbed":
                    item["status"], item["error"] = "downloading", ""
                elif latest and latest.state == "imported":
                    item["status"], item["error"] = "available", ""
                elif latest and latest.state in ("failed", "import-failed"):
                    item["status"] = "failed"
                    item["error"] = latest.detail or "ROMarr could not complete the request."
                elif status == "searching":
                    # Between releases: nothing of this attempt reached a client.
                    item["status"] = "failed"
                    item["error"] = ("ROMarr restarted before trying the next release; "
                                     "nothing was handed off.")
                else:
                    item["status"] = "failed"
                    item["error"] = (
                        "The server restarted during download handoff. "
                        "Check the download client's queue and history before retrying.")
                if status == "searching":
                    # The refusal `request` would have counted on Wanted.
                    platform = resolve(str(item.get("platform") or ""))
                    if platform is not None:
                        self._count_wanted_attempt(str(item.get("game") or ""), platform.slug,
                                                   item["error"])
                item["updated_at"] = now_iso()
                changed = True
        if changed:
            self.save()

    def latest_seerr_request(self) -> "SeerrRequest | None":
        """Return the most recently updated integration row, or ``None``.

        Used by the ``/api/v1/integration/requests/current`` endpoint so the
        external platform can poll a single, most-fresh status in one call
        without having to enumerate the full queue.
        """
        rows = self.settings.get("integration_requests", [])
        if not isinstance(rows, list) or not rows:
            return None
        latest: dict = rows[0]
        for row in rows[1:]:
            if row.get("updated_at", "") > latest.get("updated_at", ""):
                latest = row
        return SeerrRequest(
            external_request_id=str(latest.get("id", "")),
            name=str(latest.get("name", "")),
            platform=str(latest.get("platform", "")),
            status=str(latest.get("status", "requested")),
            assets=list(latest.get("assets") or []),
            error=str(latest.get("error", "")),
            created_at=str(latest.get("created_at", "")),
            updated_at=str(latest.get("updated_at", "")),
        )


def to_jsonable(value: Any) -> Any:
    """dataclasses -> dicts, for the API layer."""
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, list):
        return [to_jsonable(v) for v in value]
    return value
