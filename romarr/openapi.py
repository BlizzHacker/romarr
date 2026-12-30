"""The OpenAPI description, generated from the routes that actually exist.

Written by walking `app.py` for its route literals rather than by hand. A
hand-maintained spec is a second source of truth that drifts the first time
somebody adds an endpoint and forgets, and a spec that documents a route the
server does not serve is worse than no spec -- a client generated from it
fails at runtime with a 404 that looks like a server fault.

`test_openapi.py` fails if any served route is missing a description, so the
drift is a test failure rather than a support question.
"""

from __future__ import annotations

import pathlib
import re

from . import account_roles

VERSION = "3.1.0"

#: One line per route. Anything served and not described here fails the test,
#: which is the whole mechanism keeping this honest.
DESCRIPTIONS: dict[str, tuple[str, str]] = {
    account_roles.ACCOUNT: ("GET", "Return the role and identity of the current ROMarr account."),
    account_roles.INBOX: ("GET", "List personal account requests, or all requests for an owner."),
    account_roles.LIBRARY: ("GET", "List library items visible to a member."),
    account_roles.DOWNLOAD: ("GET", "Download a library file visible to a member by its scoped ID."),
    account_roles.KEYS: ("GET", "List scoped API keys in the current OIDC account."),
    "/api/v1/account-platforms": ("GET", "List supported platforms for a member account."),
    "/api/v1/soundtracks/game": ("GET", "What soundtrack RomM holds for a game (`id` = RomM game id) and what ROMarr added."),
    "/api/v1/soundtracks/search": ("GET", "Ranked soundtrack candidates from the enabled sources, plus manual-search links."),
    "/api/v1/soundtracks/torrents": ("GET", "Indexer search for a soundtrack with hand-typed terms; results are unscored."),
    "/api/v1/soundtracks/torrents/grab": ("POST", "Send a picked soundtrack torrent to the download client; not imported as a ROM."),
    "/api/v1/soundtracks/torrents/cancel": ("POST", "Stop watching a game's soundtrack torrent; the torrent stays in the download client."),
    "/api/v1/soundtracks/library/browse": ("GET", "List one folder level of the music library: subfolders with audio counts."),
    "/api/v1/soundtracks/download": ("POST", "Start a background download-and-upload of a candidate into RomM's Jukebox; one job per game."),
    "/api/v1/soundtracks/jobs": ("GET", "Soundtrack jobs, newest first, with progress."),
    "/api/v1/soundtracks/undo": ("POST", "Remove exactly the soundtrack files ROMarr added to a game."),
    "/api/v1/soundtracks/dups": ("GET", "Verified groups of games with identical stored soundtracks, merges that can be undone, and the scan job."),
    "/api/v1/soundtracks/dups/scan": ("POST", "Start a background scan that compares stored soundtracks byte for byte (SHA-1)."),
    "/api/v1/soundtracks/dups/merge": ("POST", "Keep one game's soundtrack and remove the identical copies from the others; refuses a copy that differs."),
    "/api/v1/soundtracks/dups/unmerge": ("POST", "Re-upload the kept files to a merged game after verifying them."),
    "/api/v1/soundtracks/library/search": ("GET", "Search the read-only music library (`q`) for albums to use as a soundtrack."),
    "/api/v1/soundtracks/library/add": ("POST", "Upload an album from the music library into a game's soundtrack through RomM."),
    "/api/v1/soundtracks/targets": ("GET", "Configured RomM libraries and explicit soundtrack game selectors."),
    "/api/v1/update/prs": ("GET", "List official open ROMarr pull requests for optional owner-reviewed previews. Use the optional page query and follow next_page."),
    "/api/v1/update/releases": ("GET", "Published release catalogue filtered by stable, RC, beta or alpha eligibility. The stale flag marks saved results when the catalogue could not be refreshed."),
    "/api/v1/update/pr-preview/check": ("GET", "Compare the installed pull request preview with its current head or test merge commit."),
    "/api/v1/update/lxc/check": ("POST", "Check an official LXC channel and return a short-lived exact-build receipt."),
    "/api/v1/update/lxc/apply": ("POST", "Confirm the exact checked LXC build and start installation in the background."),
    "/api/v1/update/pr": ("POST", "Inspect an official PR author, exact head/base and completed check results without applying code."),
    "/api/v1/update/pr/apply": ("POST", "Explicitly approve a pinned fast-forward PR on an idle clean source installation after a private configuration backup."),
    "/api/v1/update/pr/restore": ("POST", "Restore the recorded prior code only if the preview source and worktree remain unchanged; preserve configuration backups."),
    "/api/v1/switch/updates": ("GET", "Bounded read-only Switch update/DLC report; refresh=1 rebuilds the cached scan."),
    "/api/v1/switch/gaps": ("GET", "Cached-only Switch gap summary; never downloads metadata or scans disk."),
    "/api/v1/switch/ignore": ("POST", "Set an explicit per-DLC ignore preference using tid and boolean ignored."),
    "/api/v1/switch/nsz": ("GET", "Built-in NSZ tools: converter backends, nsz tool and keys file presence (never key values), and recent jobs."),
    "/api/v1/switch/dbi": ("GET", "DBI USB installs (#581): whether pyusb and libusb are ready, whether a session is running, the files offered and bytes sent."),
    "/api/v1/switch/dbi/start": ("POST", "Offer Switch files from the library to DBI over USB. Takes platform (switch or switch-2) and files, relative to that library; paths outside it are refused."),
    "/api/v1/switch/dbi/stop": ("POST", "End the running DBI USB session."),
    "/api/v1/switch/package": ("POST", "Inspect one Switch package (NSP, NSZ, XCI or XCZ): its files, partitions, title IDs from tickets, and the built-in conversions it allows. Takes platform and file, or a confined path."),
    "/api/v1/switch/package/run": ("POST", "Queue one Switch package job: convert (XCI to NSP, XCZ to XCI/NSP/NSZ, NSZ to NSP without keys; NSP/NSZ to XCI with the operator's keys file), verify, merge (base, updates and DLC into one NSP, or one XCI with keys), split for FAT32, join, or firmware (copy a card's update partition). Never overwrites or removes the source; never returns key values."),
    "/api/v1/switch/nsz/convert": ("POST", "Queue one NSZ job: action decompress (NSZ/NCZ to NSP/NCA, or XCZ with the nsz tool), verify, or compress (nsz tool and the operator's keys). Takes platform and file from the Switch report, or a confined path. Never overwrites or removes the source."),
    "/api/v1/file-reports": ("GET", "Local user reports and snapshot scanner evidence; authentication required."),
    "/api/v1/file-reports/submit": ("POST", "Report a relative library file and queue a bounded snapshot scan."),
    "/api/v1/file-reports/quarantine": ("POST", "Explicitly quarantine unchanged reviewed bytes; never delete."),
    "/api/v1/file-reports/restore": ("POST", "Restore quarantined bytes without overwriting an existing destination."),
    "/api/v1/support/github": ("POST", "Prepare a reviewed GitHub issue or submit with explicit consent and an operator token."),
    "/": ("GET", "The web UI."),
    "/manifest.webmanifest": ("GET", "Constant installable app manifest."),
    "/service-worker.js": ("GET", "Online-only app service worker; no request interception or caching."),
    "/apple-touch-icon.png": ("GET", "ROMarr 180 pixel Apple home screen icon."),
    "/apple-touch-icon-precomposed.png": ("GET", "Legacy Apple home screen icon alias."),
    "/app-icon-192.png": ("GET", "Constant 192 pixel app icon."),
    "/app-icon-512.png": ("GET", "Constant 512 pixel app icon."),
    "/favicon.ico": ("GET", "The retro cartridge SVG favicon."),
    "/favicon.svg": ("GET", "The retro cartridge SVG favicon."),
    "/api/health": ("GET", "Liveness. Returns {ok} unauthenticated, the full "
                           "dependency report with a key."),
    "/metrics": ("GET", "Prometheus exposition."),
    "/login": ("GET", "The sign-in screen, or the first-run setup screen on "
                      "an install nobody has claimed. Served without a "
                      "credential; redirects to / once signed in."),
    "/link": ("GET", "Where a peering invitation link lands. A constant page, "
                     "served without a credential: the invitation is in the "
                     "URL fragment, which never reaches the server."),
    "/oidc/login": ("GET", "Start an OpenID Connect sign-in: 303 to the "
                           "configured IdP's authorization endpoint with "
                           "PKCE (S256), state and nonce. Served without a "
                           "credential — obtaining one is the point."),
    "/oidc/callback": ("GET", "The IdP's redirect back. Verifies state "
                              "against the flow cookie, exchanges the code "
                              "with the PKCE verifier, validates the id_token "
                              "(iss/aud/exp/nonce and, where possible, its "
                              "signature) and issues a session. Refuses "
                              "without a live flow cookie."),
    "/api/v1/login": ("POST", "Exchange an API key or password for a session "
                              "cookie. Requires the TOTP code when two-factor "
                              "is enrolled."),
    "/api/v1/setup": ("POST", "First-run claim: set the admin password on an "
                              "install that has none. Open only while "
                              "unclaimed, and answers 409 once it is."),
    "/api/v1/setup/status": ("GET", "Optional Setup Guide checklist: configured "
                                     "names and counts without credentials or "
                                     "connection probes. Established installs "
                                     "are not sent through the guide."),
    "/api/v1/setup/complete": ("POST", "Dismiss or finish the optional Setup Guide. "
                                        "Stores the guide choice and optional installation profile and automatic-download preference; "
                                        "the guide remains available in Settings."),
    "/api/v1/setup/dats": ("POST", "Check and load an optional No-Intro or Redump "
                                    "DAT folder visible to ROMarr. Reports missing "
                                    "folders and unreadable DATs with a useful error."),
    "/api/v1/library/cover": ("GET", "Box art for a folder-library game, read from art "
                                     "already scraped to disk (ES-DE, EmulationStation, "
                                     "RetroBat or Batocera layout). `key` is the opaque "
                                     "value in a Library card's cover URL, never a path; "
                                     "404 when that game has no safe image on disk."),
    "/api/v1/game": ("GET", "The library. `totals` splits it into files on "
                            "disk here, entries catalogued but streamed from "
                            "elsewhere, and the sum; `grand_total` is only how "
                            "many rows are cached and browsable right now. "
                            "Filterable by platform, genre, region, decade, "
                            "origin and source."),
    "/api/v1/wanted/missing": ("GET", "Games wanted but not yet found. DELETE "
                                      "the same path with game and platform "
                                      "-- as query parameters or a JSON body "
                                      "-- to drop a request without importing "
                                      "it."),
    "/api/v1/wanted/missing/bulk-delete": ("POST", "Drop multiple Monitored or Wishlist entries in one request; body requires an items list of {game, platform} objects (max 5000)."),
    "/api/v1/lookup": ("GET", "Find games by IGDB title, with per-platform library, download and monitoring state. Requires q; optional platform."),
    "/api/v1/game/manual": ("GET", "Inspect manual attachment and safe sibling PDFs for an exact library game; POST sets or clears its manual reference."),
    "/api/v1/game/manual/search": ("GET", "Search the installed Game Manuals plugin for an exact library game."),
    "/api/v1/game/manual/pdf": ("GET", "Read an attached sibling PDF or download it under the ES-DE or RetroBat naming convention."),
    "/api/v1/game/retroachievements": ("GET", "Check exact local game media against the RetroAchievements catalogue."),
    "/api/v1/retroachievements/releases": ("GET", "List a RetroAchievements set's supported releases by game link or ID, or suggest sets by file name. Needs the server's RetroAchievements key."),
    "/api/v1/game/detail": ("GET", "Read a game, library versions, metadata, wanted entry, queue and history. Use platform and id or title, with an optional library_id to select the exact library."),
    "/api/v1/wanted/add": ("POST", "Save a game/platform with boolean monitored (default true) and search (default false). Wishlist entries use monitored=false and are skipped by automatic searches. On platforms whose games have updates and DLC (PlayStation 3/4/5, PSP, Vita, 3DS, Wii U, Switch, Xbox 360, PC), entries may add parts, a list of base, update and dlc (default: the game). An optional identity object (title, summary, rating, genres, source) from a catalogue pick is kept so the import is named from it; artwork and the platform's release date are looked up by the server at import."),
    "/api/v1/wanted/required-hashes": ("POST", "Import a download for an existing game/platform on Wanted only when its RetroAchievements hash is one of hashes (a list of up to 64); an empty list clears it and cancels a replacement."),
    "/api/v1/wanted/replacement": ("POST", "Want a game already in the library again to replace file (an absolute path inside a library folder): only a download with one of hashes (1 to 64 RetroAchievements hashes) is imported, then file is deleted and the library rescanned; search starts a search now. names (release names) are tried first, and a release named like file is never taken; a download with one of base_hashes is patched with the patch RetroAchievements lists for a required hash and imported only if the output has it. Blocks on this game's releases refused earlier only for one of these hashes are lifted (unblocked)."),
    "/api/v1/wanted/preferred-group": ("POST", "Favour releases by one release group for an existing game/platform on Wanted (whole-word match in the release title, +50); an empty group clears it."),
    "/api/v1/hydra/library": ("GET", "Hydra Launcher download sources listed by library.hydra.wiki (name, .json URL, status labels), optionally filtered by ?q=; read once an hour."),
    "/api/v1/wanted/monitor": ("POST", "Set boolean monitored for an existing game/platform; false pauses automatic searches without removing the entry."),
    "/api/v1/queue": ("GET", "Active downloads, import-preview availability and client-scoped progress/ETA when available."),
    "/api/v1/downloads/monitor": ("GET", "Live download progress, transfer speeds, ETA, and per-client rollups across all configured downloaders. Accepts optional refresh=1 and client=<id>."),
    "/api/queue": ("GET", "Active downloads (legacy path)."),
    "/api/v1/history": ("GET", "What ROMarr has done."),
    "/api/v1/config": ("GET", "Settings, with every credential masked."),
    "/api/v1/widget": ("GET", "Read cached dashboard counts and the last import timestamp. Requires the X-Api-Key header."),
    "/api/v1/system/status": ("GET", "Health of every dependency, plus play-route counts."),
    "/api/v1/system/counts": ("GET", "Library and queue sizes. `games` is "
                                     "every row the library server holds; "
                                     "`games_on_disk` and `games_catalogued` "
                                     "are the two categories it adds up."),
    "/api/platforms": ("GET", "Every platform, its media, extensions, size "
                              "ceiling and how it plays on this install, "
                              "including which browser players can open it."),
    "/api/v1/players": ("GET", "The browser players — EmulatorJS, Ruffle, "
                               "js-dos, Emularity — each with what it runs, "
                               "what it does not, whether this install has it "
                               "enabled, and how many library rows it can "
                               "open. Set with ROMARR_PLAYERS."),
    "/api/v1/play": ("GET", "How one file plays: ?file= a filename or a bare "
                            "extension, ?platform=, and ?missing=1 for a row "
                            "the library server catalogues without holding "
                            "the bytes. Returns the routes on offer, the "
                            "players that would offer one and why they do "
                            "not, and — for a missing file — that there is "
                            "nothing to play or download."),
    "/api/v1/release": ("GET", "Interactive search: scored candidates with the "
                               "reason for each score."),
    "/api/v1/release/linked": ("GET", "Interactive search across your own library and "
                                      "linked friends' libraries for ?game= (and "
                                      "optional ?platform=), best first. Each row says "
                                      "whether you already have it, can copy it from "
                                      "the friend, or can only add it to Wanted."),
    "/api/v1/indexer/schema": ("GET", "The nine indexer types and their fields."),
    "/api/v1/metadata/schema": ("GET", "Metadata providers and their fields."),
    "/api/v1/metadata/lookup": ("GET", "Identify a file by ?filename=. Reports matched_by as "
                                       "'dat' or 'filename'. Pass a verified dump's "
                                       "crc/md5/sha1 (and dat_name, platform) to let hash-aware "
                                       "providers such as ScreenScraper look it up by hash."),
    "/api/v1/calendar": ("GET", "Games released recently or due soon, from "
                                "the first configured metadata provider that "
                                "can answer a date range (RAWG or IGDB). "
                                "?back= and ?ahead= are days either side of "
                                "today, and ?back= goes negative: ?back=-1 "
                                "opens the window tomorrow, which is the "
                                "forward half. Every row carries "
                                "owned=false -- these are catalogue entries, "
                                "not library rows."),
    "/api/v1/connection/schema": ("GET", "The eight notification providers."),
    "/api/v1/connection/test": ("POST", "Test ordinary configured connections. "
                                        "The host-managed Custom Script test requires a direct loopback "
                                        "request with the administrator X-Api-Key header."),
    "/api/v1/blocklist": ("GET", "Releases that will never be taken, with the "
                                 "reason each was blocked."),
    "/api/v1/tag": ("GET", "Tags, by library item."),
    "/api/v1/update": ("GET", "Update status: install shape, channel, the "
                              "latest verified version and build date when available, ROM Hub plugin "
                              "sources, and the tail of the last self-update."),
    "/api/v1/asset": ("GET", "Relay one image from a configured library "
                             "server, for pages served over https that "
                             "cannot embed http assets directly."),
    "/api/v1/portal/proxy": ("GET", "Authenticated same-origin Supportive "
                                    "Library Shell reverse proxy for "
                                    "configured library servers (RomM, Retrom, "
                                    "Gaseous, Gameyfin, GG Requestz). Relays "
                                    "HTML, API calls and assets while "
                                    "attaching stored library credentials."),
    "/api/v1/collection": ("GET", "Set-acquisition batches in progress, and "
                                  "the DATs available to plan against."),
    "/api/v1/collection/plan": ("GET", "Compare a DAT against the library: "
                                       "expected, present, missing, and why "
                                       "each dump won its group."),
    "/api/v1/collection/start": ("POST", "Queue every missing title from a "
                                         "plan as a resumable batch."),
    "/api/v1/collection/step": ("POST", "Request the next slice of a batch."),
    "/api/v1/collection/control": ("POST", "pause, resume, retry or cancel a "
                                           "batch."),
    "/api/v1/collection/reconcile": ("POST", "Fulfil Wanted titles whose "
                                             "verified dump is already in the "
                                             "library for a platform."),
    "/api/v1/collection/source": ("GET", "List game-looking qBittorrent and Transmission set torrents (all=1 lists every torrent) and selective-acquisition jobs."),
    "/api/v1/collection/arcade-rebuild": (
        "POST", "Preview an arcade set or rebuild it into a new directory using Igir. "
                "Specify platform, layout, source and dat; applying requires a current preview_token."),
    "/api/v1/collection/source/plan": ("POST", "Preview missing DAT files from a set torrent within a staging budget."),
    "/api/v1/collection/source/start": ("POST", "Select only the planned qBittorrent files and start a persistent staged acquisition."),
    "/api/v1/collection/source/step": ("POST", "Stage, verify and import completed files from the current torrent batch."),
    "/api/v1/collection/source/control": ("POST", "Cancel or retry a selective torrent acquisition."),
    "/api/v1/audit/platforms": ("GET", "List platforms with files eligible for Library Audit."),
    "/api/v1/audit/quarantine": ("GET", "Preview exact duplicates and list reversible quarantine manifests."),
    "/api/v1/audit/renames": ("GET", "Read the latest safe rename preview and durable rename journals."),
    "/api/v1/audit/renames/preview": ("POST", "Build a read-only DAT-verified single-file rename preview for one platform."),
    "/api/v1/audit/renames/apply": ("POST", "Apply explicitly selected safe renames after rechecking hashes and collisions."),
    "/api/v1/audit/renames/rollback": ("POST", "Restore a verified rename journal without overwriting existing files."),
    "/api/v1/audit/quarantine/move": ("POST", "Re-hash and quarantine selected audit files by category: exact duplicates or bad dumps."),
    "/api/v1/audit/restore": ("POST", "Restore one quarantined duplicate with collision and hash checks."),
    "/api/v1/manualimport/upload/start": ("POST", "Reserve a browser upload for JSON files [{name, size}] with exact byte lengths."),
    "/api/v1/manualimport/upload/status": ("GET", "Read saved byte offsets for an upload by id."),
    "/api/v1/manualimport/upload/chunk": ("PUT", "Stream up to 8 MiB for id, index and offset as application/octet-stream."),
    "/api/v1/manualimport/upload/finish": ("POST", "Finish a complete browser upload by id and return its Manual Import preview directory."),
    "/api/v1/manualimport/upload/discard": ("POST", "Discard one browser upload by id without removing imported library files."),
    "/api/v1/manualimport": ("GET", "Scan a directory for files ROMarr could adopt. Use offset and limit (1–2000), then pass next_offset to continue."),
    "/api/v1/manualimport/patch": ("POST", "Review or explicitly confirm import of a matching IPS/BPS/UPS sidecar. Requires configured source roots and a fresh review token."),
    "/api/v1/backup": ("GET", "A restorable snapshot. Credentials are stripped "
                              "unless ?secrets=1."),
    "/api/v1/restore": ("POST", "Restore a backup."),
    "/api/v1/export": ("GET", "Library, wanted or blocklist as JSON or CSV."),
    "/api/v1/frontend/formats": ("GET", "Available frontend export formats."),
    "/api/v1/frontend/portable": ("GET", "Download or preview a per-platform RetroArch playlist, Pegasus metadata or Steam Deck desktop launcher ZIP from local folders. Client mount and core paths are not read or written on the server."),
    "/api/v1/frontend/export": ("GET", "LaunchBox XML, ES-DE gamelist.xml or "
                                       "Playnite JSON."),
    "/api/v1/hub/catalogue": ("GET", "Search the plugin catalogue."),
    "/api/v1/capabilities": ("GET", "The capability directory: every built-in "
                                    "feature, built-in plugin and ROM Hub plugin "
                                    "(official, community and newly published), "
                                    "grouped by what it does, with where it works, "
                                    "its status here and the one action that turns "
                                    "it on. Filter with q, group, kind, os, platform "
                                    "and status; live=1 explicitly previews the published official "
                                    "catalogue."),
    "/api/v1/capabilities/activate": ("POST", "Open setup or turn on an app-bundled "
                                              "capability by id (feature:, builtin: "
                                              "or plugin:). Answers next: the page "
                                              "to open or the plugin to configure."),
    "/api/v1/hub/plugins": ("GET", "The plugin catalogue, unfiltered."),
    "/api/v1/downloaders/plugins": ("GET", "Downloader plugin status and registered client types."),
    "/api/v1/hub/igir": ("GET", "Igir v5.8.1 1G1R front-end status, default profile, and CLI execution (POST runs or previews an Igir 1G1R job with {romm} output tokens)."),
    "/api/v1/hub/exo2romm": ("GET", "eXo2romm eXoDOS-to-RomM ZIP repackager status, attribution to derkommutator, and defaults (POST previews or repackages eXoDOS game zips)."),
    "/api/v1/hub/compressatorium": ("GET", "Compressatorium plugin status: whether it is installed and enabled, the service address batch decompression uses and where it comes from (env or plugin), whether an API key is saved, and credit to pacnpal/Compressatorium. Never returns the key (POST saves the address or key)."),
    "/api/v1/conversion/formats": ("GET", "Format recommendations for converting a library: every platform with a recommendation, or with ?platform= (and optionally ?player=) the players that platform has, the format each reads, and which formats ROMarr cannot write or verify and why. Based on ROMarr's own table, written with reference to rom-converto's recommended formats (DevYukine/rom-converto, MIT)."),
    "/api/v1/conversion/preview": ("POST", "Read-only format preview for a folder: {directory, platform, player, format, output_dir}. Returns, per source, the target format, the Compressatorium mode and tool, the files a cue or gdi names, companion files (.sbi, saves, patches) and .m3u playlists, multi-disc sets, an estimated saving range, how the output would be verified, and an explicit unsupported result with a code and reason for anything the tools cannot do. Writes nothing."),
    "/api/v1/conversion/run": ("POST", "Convert a folder. A dry run (the plan) unless the body says dry_run: false. A real run converts into a staging folder, verifies by restoring and comparing every byte, publishes without overwriting, records a manifest with tool versions, and never removes an original. Needs a configured Compressatorium service."),
    "/api/v1/conversion/runs": ("GET", "Recorded conversion runs, newest first, or one run in full with ?id= (source and output hashes, verification, tool versions, cleanup log)."),
    "/api/v1/conversion/cleanup": ("POST", "Remove the originals of a recorded run: {run_id, authorize: true, only}. Refused unless authorize is exactly true. Each original is removed only if the converted output still matches its recorded hash and the original is still the file that was verified; companion files are never removed; unverifiable outputs are never eligible."),
    "/api/v1/hub/mdm": ("GET", "Mister Download Manager (direct downloads) plugin status: whether it is installed and enabled, whether its mode is set (then the Standalone Direct HTTP and BitTorrent (MDM) clients use its settings), the mode, remote URL, connections and category, whether an API token is saved, and credit to anefzaoui/misterdownloadmanager. Never returns the token (POST saves the settings)."),
    "/api/v1/arcade-punks": ("GET", "Arcade Punks status: whether its ROM Hub plugin is enabled, which configured client each link kind (nzb, torrent, mega, rapidgator) goes to, the NZBGet and Usenet setup from the Arcade Punks guides, and credit. Holds no credentials."),
    "/api/v1/arcade-punks/search": ("GET", "Search the public Arcade Punks catalogue through its ROM Hub plugin (q, limit). Each item carries the post link, where members download, and the pack parsed from its title: kind, front end, device, capacity, platform."),
    "/api/v1/release/push": ("POST", "Grab a pasted link: a magnet or an http(s) URL becomes a release and is queued, downloaded and imported like any grab. .nzb goes to Usenet, .torrent to the torrent client, anything else to the direct or file-host route."),
    "/api/v1/arcade-punks/grab": ("POST", "Send one Arcade Punks NZB zip, .torrent, Mega or Rapidgator link to the client that can take it. Queued and imported like a grab when a platform is known; otherwise downloaded and recorded only."),
    "/api/v1/hub/fleet": ("GET", "Multi-device and network library sync profiles for ES-DE, RetroPie/ArcadePunks, Batocera, Argosy, Grout, Steam Deck, and RetroArch WebDAV (POST builds a 1G1R + gamelist.xml sync plan)."),
    "/api/v1/plugins/builtin": ("GET", "Built-in plugins that ship with ROMarr (Handheld Sync, the RetroBridge workflow, and one connector plugin per add-on connection type), with whether each is switched on, its category, credit, guide and licence note."),
    "/api/v1/plugins/builtin/toggle": ("POST", "Switch a built-in plugin on or off (`slug`, boolean `enabled`)."),
    "/api/v1/targets": ("GET", "Every send-to target (devices, frontends, emulators, FPGA consoles, flash carts and disc loaders ROMarr can fill), with whether each is switched on, what it accepts, its options and its saved destination, plus the current send."),
    "/api/v1/targets/job": ("GET", "The running or last send: progress, the plan's counts and the result (written, linked, merged, unchanged, kept and failed files)."),
    "/api/v1/targets/save": ("POST", "Save one target's destination, device path, options and what to include (`slug`, `destination`, `device_root`, `options`, `include`)."),
    "/api/v1/targets/plan": ("POST", "Preview a send without writing: every file it would write, the games it would skip and why, and BIOS files it cannot find (`slug`, `platform`, `options`, `include`, `device_root`, `all_bios`, `limit`)."),
    "/api/v1/targets/send": ("POST", "Start a send into an existing folder on the ROMarr host (`slug`, `destination`, `platform`, `options`, `include`, `device_root`, boolean `link` and `overwrite`). Never deletes; files the device already has are kept unless `overwrite`, and device saves are never replaced. 409 while another send runs."),
    "/api/v1/targets/job/cancel": ("POST", "Ask the running send to stop after the file it is writing."),
    "/api/v1/targets/bundle": ("POST", "Download a zip of the settings files and BIOS a send would write, plus ROMARR-FILES.tsv listing where each game goes, for a device ROMarr cannot reach as a folder. Same body as /api/v1/targets/plan, plus boolean `with_bios`."),
    "/api/v1/handheld/status": ("GET", "Handheld Sync overview: whether it is on, its settings (no secrets), OS profiles, exclude templates, collection-builder templates and the current job. 404 while the plugin is off, like every /api/v1/handheld route."),
    "/api/v1/handheld/presets": ("GET", "Saved projection and deploy presets (`kind` project-rom, project-bios, deploy-rom or deploy-bios to filter). Deploy presets say only whether a password is saved."),
    "/api/v1/handheld/mappings": ("GET", "The OS folder mapping tables: name, ROM or BIOS, whether bundled or edited, and row count."),
    "/api/v1/handheld/mapping": ("GET", "One mapping table's TSV text (`name`, e.g. roms-batocera)."),
    "/api/v1/handheld/protected": ("GET", "The protected-folder packs: device folders Handheld Sync never writes to or deletes from."),
    "/api/v1/handheld/job": ("GET", "The running or last Handheld Sync job, with progress and its result (plans, deploy summaries, tool output, audits), plus recent job history."),
    "/api/v1/handheld/health": ("GET", "Eight checks: RomM 5.5.2 or newer, folder permissions, hardlinks on one filesystem, mapping tables, presets, arcade routing, built projections and rclone."),
    "/api/v1/handheld/projections": ("GET", "Projection folders built so far and whether each has its inventory TSV."),
    "/api/v1/handheld/inventory": ("GET", "The folder/file inventory TSV of one projection (`name`)."),
    "/api/v1/handheld/settings": ("POST", "Save the projections folder (`projections_root`, must share a filesystem with the library), and optionally a RomM address (`romm_url`) and API token (`romm_api_token`, stored apart and never returned)."),
    "/api/v1/handheld/presets/save": ("POST", "Save a preset (`kind`, `preset`, optional `previous_name` to rename). A deploy preset's `password` is obscured by rclone and stored apart from the preset."),
    "/api/v1/handheld/presets/delete": ("POST", "Delete a preset (`kind`, `name`) and any password saved for it."),
    "/api/v1/handheld/presets/copy": ("POST", "Copy a preset (`kind`, `name`, `new_name`, optional `to_kind`, `source`, `remote_path`), e.g. a ROM deploy into its BIOS twin."),
    "/api/v1/handheld/presets/password": ("POST", "Set or clear (empty `password`) the SFTP password of a deploy preset (`kind`, `name`)."),
    "/api/v1/handheld/mappings/save": ("POST", "Save a mapping table (`name` roms-* or bios-*, `text` as TSV). Unsafe folder names are refused."),
    "/api/v1/handheld/mappings/delete": ("POST", "Delete a mapping table (`name`). A bundled table can be restored later."),
    "/api/v1/handheld/mappings/restore": ("POST", "Put a bundled mapping table back to ROMarr's default (`name`)."),
    "/api/v1/handheld/protected/save": ("POST", "Save the protected-folder packs (`text`)."),
    "/api/v1/handheld/protected/restore": ("POST", "Put the protected-folder packs back to ROMarr's default."),
    "/api/v1/handheld/project": ("POST", "Start a projection job (`name`, `kind` rom or bios, boolean `apply`). Without apply it is a dry run listing adds, updates and deletes; with it ROMs are hardlinked and BIOS files downloaded and MD5-checked. 409 while another job runs."),
    "/api/v1/handheld/deploy": ("POST", "Push a projection to a handheld over SFTP with rclone (`kind` deploy-rom or deploy-bios, `name`, `dry_run` true by default, optional `endpoint` lan or wan). ROMs sync with --delete-after and --max-delete; BIOS files are only copied."),
    "/api/v1/handheld/deploy/test": ("POST", "Test a deploy preset's SFTP login: list the device folder, then make and remove a sentinel folder (`kind`, `name`, optional `endpoint`)."),
    "/api/v1/handheld/tools": ("POST", "Run a curation tool on the RomM catalogue (`tool` export, setops, build-preview, build-create, import-preview or import-create). The two create tools make a new RomM collection and need a token with collections.write."),
    "/api/v1/handheld/audit": ("POST", "Run an audit (`audit` coverage, arcade, duplicates, hygiene or arcade-sources). Read-only."),
    "/api/v1/handheld/job/cancel": ("POST", "Ask the running job to stop at the next file."),
    "/api/v1/handheld/job/reset": ("POST", "Forget a job that never finished so a new one can start."),
    "/api/v1/handheld/purge": ("POST", "Remove left-over temporary files in the projections folder and clear job history."),
    "/api/v1/chat": ("POST", "Send one message to the built-in chat agent and stream its reply as NDJSON events (text, tool_call, tool_result, confirm, notice, error, done). Refused while the agent is disabled."),
    "/api/v1/chat/confirm": ("POST", "Approve or decline one action the chat agent proposed (`id`, boolean `approve`), then stream the rest of the reply as NDJSON. Single-use; only the user the action was proposed to can answer it."),
    "/api/v1/chat/config": ("GET", "Chat agent settings: enabled, provider (ollama, openai, anthropic), base URL, model, tool mode and limits. The API key is never returned, only whether one is saved (POST saves)."),
    "/api/v1/chat/models": ("POST", "Models the chat provider offers (Ollama reads /api/tags), using saved settings with any unsaved form values on top."),
    "/api/v1/chat/test": ("POST", "Check the chat provider answers with the key and that the chosen model exists. Never echoes the key."),
    "/api/v1/chat/history": ("GET", "This user's chat agent conversation and any action still waiting for confirmation (DELETE clears it)."),
    "/api/v1/cloud": ("GET", "Cloud storage overview: whether rclone and FUSE are available, connections, jobs, mounts and their state, recent runs, saved OAuth app client ids and which file-host accounts are set. Never returns a token, password, API key or client secret."),
    "/api/v1/cloud/providers": ("GET", "Every storage provider the installed rclone supports, with its configuration options, plus the built-in Google Drive and OneDrive clients."),
    "/api/v1/cloud/browse": ("GET", "List one folder of a connection (`remote`, `path`); folders first, at most 5,000 entries."),
    "/api/v1/cloud/about": ("GET", "Used, free and total space of a connection (`remote`), when the provider reports it."),
    "/api/v1/cloud/runs": ("GET", "Recent cloud job and import runs with progress (files, bytes, errors) and their result."),
    "/api/v1/cloud/oauth/callback": ("GET", "Where Google or Microsoft returns the browser after a built-in sign-in that uses this ROMarr's own address as the redirect; finishes the sign-in and redirects to the Cloud page."),
    "/api/v1/cloud/remotes": ("POST", "Add an rclone connection that needs no browser sign-in (`name`, `type`, `label`, `params` from the provider's options). Passwords are obscured by rclone; tokens cannot be set here."),
    "/api/v1/cloud/remotes/delete": ("POST", "Remove a connection (`id`). Refused while a job or mount uses it. Cloud files are not touched."),
    "/api/v1/cloud/signin/start": ("POST", "Start a browser sign-in. rclone engine: `type`, `name`, optional `use_own_app`; built-in engine: `type` gdrive|onedrive and `redirect` paste|callback. Returns the provider URL to open."),
    "/api/v1/cloud/signin/finish": ("POST", "Finish a sign-in with the `address` the browser landed on (http://127.0.0.1:53682/?state=...&code=...). The state must match the waiting sign-in."),
    "/api/v1/cloud/signin/cancel": ("POST", "Abandon the sign-in in progress."),
    "/api/v1/cloud/apps": ("POST", "Save your own Google or Microsoft OAuth app (`provider` gdrive|onedrive, `client_id`, `client_secret`). A blank or masked secret keeps the saved one."),
    "/api/v1/cloud/link": ("POST", "Create a public share link for a file or folder on an rclone connection (`remote`, `path`), where the provider supports it."),
    "/api/v1/cloud/jobs": ("POST", "Create or update a job: `kind` backup|sync|offload|import|settings, `remote`, `remote_path`, `local_path` (confined to library and download folders; offload: library folders only and `confirm` true), `platform`, `interval_hours`, `keep`."),
    "/api/v1/cloud/jobs/delete": ("POST", "Delete a job (`id`). Nothing in the cloud or the library is touched."),
    "/api/v1/cloud/jobs/run": ("POST", "Run a job now (`id`); returns the run, which /api/v1/cloud/runs then reports on."),
    "/api/v1/cloud/import": ("POST", "Import once from a connection: a cloud `path` (file or folder) or a Google Drive share `link`, into `platform` (detected when blank), through the normal import with DAT verification."),
    "/api/v1/cloud/mounts": ("POST", "Create or update a mount: `remote`, `remote_path`, `mount_point` (an empty folder under /mnt, /media, /srv, a library or download folder), `cache_mode`, `auto`, `allow_other`. Needs rclone and FUSE."),
    "/api/v1/cloud/mounts/delete": ("POST", "Unmount and delete a mount (`id`)."),
    "/api/v1/cloud/mounts/mount": ("POST", "Mount now (`id`)."),
    "/api/v1/cloud/mounts/unmount": ("POST", "Unmount now (`id`)."),
    "/api/v1/cloud/hosts": ("POST", "Save and test a file-host account: `kind` rapidgator (`login`, `password`, optional 2FA `code`) or 1fichier (`api_key`). Used to fetch that host's links on grabs. A blank or masked secret keeps the saved one."),
    "/api/v1/cloud/hosts/delete": ("POST", "Remove a file-host account (`kind`)."),
    "/api/v1/mcp": ("GET", "MCP connection manifest (GET), or authenticated stateless JSON-RPC MCP transport (POST). GET text/event-stream returns 405; no standalone SSE stream is offered."),
    "/api/v1/hub/archive-org/auth": ("POST", "Save or clear host-managed Archive.org credentials; returns status without credentials."),
    "/api/v1/hub/plugin": ("POST", "Install, repair, enable, disable or uninstall a plugin."),
    "/api/v1/hub/plugin/sync": ("GET", "Read the progress and result of a plugin sync."),
    "/api/v1/hub/plugin/detail": ("GET", "One installed plugin's dashboard: what it does, its "
                                         "settings (secrets as set/not set), how to use it "
                                         "and its README."),
    "/api/v1/hub/plugin/sync-start": ("POST", "Sync an enabled plugin using its saved settings."),
    "/api/v1/hub/plugin/config": ("POST", "Save an installed plugin's settings; secrets go "
                                          "to ROM Hub's secret store."),
    "/api/v1/hub/plugin/run": ("POST", "Use a plugin from its dashboard: search it alone, "
                                       "run a self-test, enrich a RomM game, or list its cores, "
                                       "assets or firmware."),
    "/api/v1/hub/plugin/deliver": ("POST", "Deliver one plugin search result via ROM Hub import (full payload & archive inspection), JDownloader 2 (URL/filename validation before handoff), or allowlisted Browser handoff (URL/filename validation; browser downloads are not inspected post-download)."),
    "/api/v1/hub/plugin/delivery": ("POST", "Save per-plugin preferred delivery mode (auto, direct, jdownloader, or browser)."),
    "/api/v1/hub/plugin/update-all": ("POST", "Update all installed ROM Hub plugins (or one plugin when `slug` is provided) that have newer verified versions available."),
    "/api/v1/hub/safety": ("GET", "Strict payload and executable malware guard status: blocked extensions, covered ROM platforms, magic-byte/archive inspection, and recent blocked payloads."),
    "/api/v1/hub/source/check": ("POST", "Whether a repository URL may be "
                                         "installed from."),
    "/api/v1/hub/source/install": ("POST", "Validate a repository against configured "
                                           "plugin source hosts, then install it "
                                           "through ROM Hub. Reports the actual "
                                           "installer outcome; requires authentication."),
    "/api/v1/hub/catalog/preset": ("POST", "Register named self-hosted ROM Hub forge catalogs (romarr, unofficial, moveweight, blizzhackers)."),
    "/api/v1/hub/starter-pack": ("POST", "Operator-triggered 1-click setup: connect git.romarr.app and install the 5 open-source starter plugins."),
    "/api/v1/hub/submit": ("POST", "Validate a catalogue submission and return "
                                   "a link. ROMarr does not post it."),
    "/api/v1/capture": ("POST", "Catalogue rows captured by the browser "
                                "extension from a page the operator visited, "
                                "for sites no HTTP client can read. Validated "
                                "as untrusted input: bounded size, a known "
                                "source, URLs only on that source's own "
                                "hosts, and platforms resolved rather than "
                                "guessed. Appends to idx-<slug>.jsonl and "
                                "reports what was indexed, already known, "
                                "skipped and unmapped."),
    "/api/v1/capture/status": ("GET", "Whether this install can accept a "
                                      "capture: the sources it knows and "
                                      "whether the index directory is "
                                      "writable. What the extension's "
                                      "connection test calls."),
    "/api/v1/extension/downloads": ("POST", "Queue a multi-file download batch "
                                            "extracted by the browser extension "
                                            "or poll recent batch status (GET)."),
    "/api/v1/extension/completed": ("POST", "Record completed local Chrome "
                                            "downloads from the browser extension "
                                            "and optionally adopt them."),
    "/api/v1/webhook": ("POST", "Inbound game request from a front-end."),
    "/api/request": ("POST", "Request a game. On platforms whose games have updates and DLC, requests may add parts, a list of base, update and dlc (default: the game); parts an import does not bring stay on Wanted."),
    "/api/v1/integration/info": ("GET", "Integration service info: name, version, capabilities."),
    "/api/v1/integration/requests": ("POST", "Accept a game request from an external platform "
        "(Cartridge). Starts the same search + grab pipeline; "
        "returns a stable request_id to poll. GET lists all tracked requests."),
    "/api/v1/integration/requests/current": ("GET", "The most recently updated integration request — "
        "id, name, platform, status, assets, error."),
    "/api/v1/health/report": ("GET", "The Health report: every problem ROMarr can detect "
        "(unreachable or rejected services, old upstream versions, missing tools, "
        "broken plugins, failed or stalled jobs, stalled downloads, low disk, "
        "permissions, invalid settings, a broken update path), each with a "
        "plain-language explanation, a recommended fix and any safe one-click fixes. "
        "Checks share a time limit; checks_run counts completed check groups and checks_total "
        "counts attempted groups. Unfinished checks produce warnings; when backup status is unknown, "
        "the backup object has null exists, age_seconds and fresh fields."),
    "/api/v1/health/fix": ("POST", "Run one Health fix by id. Safe fixes (re-test, "
        "retry a task, back up, clear a provably stale update lock) run at once; "
        "destructive ones need confirm=true and a settings backup under a day old."),
    "/api/v1/health/support-bundle": ("GET", "Download a redacted support bundle (zip): "
        "report, status, settings, tasks, queue and logs with secrets, URL credentials "
        "and personal paths replaced by placeholders."),
    "/api/v1/system/tasks": ("GET", "The scheduled jobs: interval, last run, "
                                    "last result."),
    "/api/v1/log/tail": ("GET", "The live process log: records after ?since=, "
                                "filtered to ?level= and up."),
    "/api/v1/discover": ("GET", "Browse a storefront shelf: "
                                "?shelf=popular|new|upcoming, served by the "
                                "first configured provider that can browse "
                                "(RAWG or IGDB) and named in provider_label. "
                                "Rows carry owned=false -- they come from a "
                                "catalogue, not from your library. `error` "
                                "says which credential is actually missing."),
    "/api/v1/stats/summary": ("GET", "The counts the stats card and the friend leaderboard show: games, completed, playing, hours logged, platforms (#582)."),
    "/api/v1/stats/card.svg": ("GET", "A shareable stats card as an SVG download; theme=dark or light (#582)."),
    "/api/v1/leaderboard": ("GET", "This server and each confirmed friend, ranked by sort (completed, hours, games, playing, platforms). Friends that do not share are listed without numbers (#585)."),
    "/api/v1/system/storage": ("GET", "Where ROMarr keeps its state (romarr.json, SQLite, PostgreSQL or MySQL/MariaDB, never with credentials) and whether the shared Redis cache answers (#579, #583). taken_over is true when another ROMarr has claimed the state database, so this one no longer saves."),
    "/api/v1/game/art.svg": ("GET", "One game's artwork at a frontend's size as SVG: layout grid, wide, hero or square, built from the stored cover (#584)."),
    "/api/v1/stats": ("GET", "What this install has done: events, imports by "
                             "platform, grabs by indexer, shelf totals."),
    "/api/v1/game/meta": ("GET", "The shelf: status, rating and notes, for "
                                 "one game (?platform=&game=) or all. POST "
                                 "{platform, game} with any of status, rating, notes, "
                                 "preferred_version or additional_titles (other names "
                                 "searched and matched as aliases, #744) to change them."),
    "/api/v1/game/roulette": ("GET", "Backlog roulette: one shelf game at "
                                     "random (?status=shelved[,playing]&platform=)."),
    "/api/v1/lists/offers": ("GET", "Current, announced, and previously observed free-to-keep offers, with dates and official store links."),
    "/api/v1/lists/owned": ("GET", "Search and page cached storefront libraries. "
                                   "Returns titles, storefronts and sync status without credentials."),
    "/api/v1/lists/device": ("POST", "Replace one authenticated device library report. "
                                    "Accepts game names and install state without credentials or paths."),
    "/api/v1/importlist": ("GET", "Import lists and how many titles each has "
                                  "fed into Wanted."),
    "/api/v1/importlist/schema": ("GET", "The list types and their fields."),
    "/api/v1/importlist/reconnect": ("POST", "Validate and save a replacement storefront credential and its library snapshot."),
    "/api/v1/importlist/preview": ("POST", "Parse a list without saving it: "
                                           "titles and platform resolution."),
    "/api/v1/connection": ("GET", "Configured notification connections, "
                                  "webhook URLs masked."),
    "/api/v1/queue/import-plan": ("POST", "Confirm a bundle import using the row's id (or its index), source-and-request token, mode, and primary/role choices. Unknown package identities require manual review."),
    "/api/v1/queue/action": ("POST", "Act on one queue row by id (or, for older clients, by index): retry "
                                     "re-runs the request, remove forgets it; resume-retained explicitly resumes an owned retained collection."),
    "/api/v1/search/bulk": ("GET", "The bulk search running now, or how the last one went: scope, total, done, grabbed, not_found, skipped, current and message."),
    "/api/v1/search/bulk/cancel": ("POST", "Stop the bulk search after the game it is on."),
    "/api/v1/search/sources": ("GET", "Configured search sources (Prowlarr, direct indexers, Hydra group, and ROM Hub search plugins) available for per-platform restrictions."),
    "/api/v1/queue/clear": ("POST", "Empty the queue, or only the rows in "
                                    "{state} (e.g. failed or imported)."),
    "/api/v1/backlog/journal": ("GET", "A game's play journal and screenshots (?title=&platform= or ?game_key=): dated sessions newest first, each with minutes and a note, and the screenshot list."),
    "/api/v1/backlog/journal/delete": ("POST", "Delete one play journal entry ({id})."),
    "/api/v1/backlog/screenshot": ("GET", "One uploaded screenshot's image (?id=), served with the type its bytes prove."),
    "/api/v1/backlog/screenshot/delete": ("POST", "Delete one uploaded screenshot ({id})."),
    "/api/v1/lancache/prefill": ("GET", "LanCache prefill: which prefill programs (SteamPrefill, EpicPrefill, BattleNetPrefill) are set up, the mode, OS and schedule they run with, and the last run (running, exit code, the end of its output)."),
    "/api/v1/lancache/check": ("GET", "Whether Steam on this network would use the LanCache: resolves lancache.steamcontent.com and compares it with lancache_address (or any private address when that is blank)."),
    "/api/v1/i18n": ("GET", "The web UI's translated strings: the chosen language (?lang=, else the ui_language setting, else Accept-Language, else English), the languages ROMarr has and their strings, keyed by the English text."),
    "/api/v1/game/trending-mods": ("GET", "The mods trending on Nexus Mods for a game (?title=), when nexus_mods_api_key is set: name, summary, author, endorsements and link for up to ten mods, and the game's trending page. Cached for six hours."),
    "/api/v1/game/time-to-beat": ("GET", "How long a game takes to beat (?title=), from IGDB when it is configured: seconds to finish hastily, normally and completely, and how many players reported. Cached for a week."),
    "/api/v1/themes": ("GET", "Web UI themes: the built-in and community themes shipped with ROMarr (including global seasonal themes) and the user's own (at most 50), each with an id, name, author, description, base mode (dark, light or sepia), corner radius (sharp, default or round), optional font, look and texture words, and one #rrggbb colour per token; plus the token list, bases, radii, word choices, and seasonal calendar metadata."),
    "/api/v1/discover/saved": ("GET", "Saved Discover filters: each has a name, mode (library or web), shelf, genre, platform, sort and search text. At most 20."),
    "/api/v1/discover/scene": ("GET", "Latest scene game and console releases from xREL.to (?limit=1-100, ?refresh=1), cached for 30 minutes. Each row has the release name, group, pre time, game title, platform when the name declares one, and whether the library already owns it."),
    "/api/v1/discover/platform": ("GET", "Browse one platform's catalogue: "
                                         "?platform=<slug or name>&sort="
                                         "popular|released|rating|name&q="
                                         "<title search>&page=&limit=&provider=, from the "
                                         "first configured provider that lists "
                                         "the platform (RAWG or IGDB). Each row "
                                         "carries state (library, downloading, "
                                         "monitored, unmonitored or empty) and "
                                         "owned; has_more says whether a next "
                                         "page exists. Pass page 1's provider "
                                         "back as ?provider= for later pages."),
    "/api/v1/discover/library": ("GET", "Browse the library you already "
                                        "have: ?shelf=top-rated|recent|"
                                        "recently-added|hidden-gems|"
                                        "multiplayer|anniversary|by-genre|"
                                        "by-franchise|by-company, the last "
                                        "three with ?value=. Needs no API "
                                        "key -- the metadata is your own."),
    "/api/v1/calendar/library": ("GET", "A calendar over the dates your "
                                        "library server actually holds: "
                                        "?view=releases (anniversaries)|"
                                        "added|updated|upcoming, ?month="
                                        "YYYY-MM and ?day=. Reports its own "
                                        "coverage; ?decade=1990s still lists "
                                        "that decade."),
    "/api/v1/peer": ("GET", "Peered ROMarr instances: scope, access and "
                            "confirmation state. Tokens never appear here."),
    "/api/v1/peer/invite": ("POST", "Mint a one-time invitation: a link that "
                                    "carries no secret, a short claim code "
                                    "that does, and the older pasted blob."),
    "/api/v1/peer/redeem": ("POST", "Redeem a friend's pasted invitation "
                                    "blob, without calling their server."),
    "/api/v1/peer/claim": ("POST", "Redeem a friend's invitation link with "
                                   "the claim code they sent separately. "
                                   "Calls their server and keeps the token."),
    "/api/v1/peer/accept": ("POST", "Called BY a peer redeeming your "
                                    "invitation, with either the long secret "
                                    "or the short claim code; held "
                                    "unconfirmed, and returns the token."),
    "/api/v1/peer/confirm": ("POST", "Confirm a peer that redeemed your "
                                     "invitation."),
    "/api/v1/peer/policy": ("POST", "Set one peer's scope and access."),
    "/api/v1/peer/shelf": ("GET", "Peer-facing: the projection this peer may "
                                  "see. Peer id + token headers."),
    "/api/v1/peer/netplay": ("POST", "Peer-facing: answer a session offer by "
                                     "matching its DAT hash against this "
                                     "library."),
    "/api/v1/hashes": ("GET", "How many dumps netplay can prove, by "
                              "platform. Populated by audits and imports."),
    "/api/v1/hashes/seed": ("POST", "Fill the hash index from the library "
                                    "server's own hashes, so netplay works "
                                    "without walking the whole library."),
    "/api/v1/peer/romm": ("POST", "Befriend somebody running a plain RomM, "
                                  "using an account on their server. Needs "
                                  "nothing installed on their side."),
    "/api/v1/friends/shelf": ("GET", "Browse what a friend shares with you. "
                                     "Filtered here, fetched from them at "
                                     "most once every two minutes."),
    "/api/v1/friends/want": ("POST", "Add a title seen on a friend's shelf to "
                                     "your own Wanted list; your indexers "
                                     "acquire it, not your friend."),
    "/api/v1/friends/netplay": ("POST", "Offer a friend a game to play, "
                                        "carrying the SHA1 of your dump so "
                                        "both sides agree on the bytes."),
    "/api/v1/netplay/types": ("GET", "List all supported multiplayer and co-op "
                                     "session types (RetroArch, Fightcade, "
                                     "Dolphin, PPSSPP, Wolf/Moonlight, Parsec, "
                                     "RomM/JellyEmu Web, Custom/LAN)."),
    "/api/v1/netplay/invites": ("GET", "List active and incoming netplay "
                                       "invitations; POST creates and shares "
                                       "a new invitation."),
    "/api/v1/peer/netplay/invite": ("POST", "Peer-facing: receive a netplay "
                                            "session invitation from a paired "
                                            "ROMarr friend."),
    "/api/v1/trailers/search": ("GET", "Query the installed Game Trailers plugin for official HD trailers and retro commercials."),
    "/api/v1/communities/discover": ("GET", "Query the installed Game Communities plugin for Subreddits, Forums, Wikis, and Fan Sites."),
    "/api/v1/communities/submit": ("POST", "Submit a Subreddit, Forum, Wiki, or Fan Site to the local Game Communities catalog."),
    "/api/v1/discords/submit": ("POST", "Submit a game or community Discord invite to Discover Discords."),
    "/api/v1/discords/discover": ("GET", "Query the installed Discover Discords "
                                         "ROM Hub plugin for game, platform, "
                                         "or library Discord communities."),
    "/api/v1/friends/fetch": ("POST", "Download and import a game from a RomM or ROMarr "
                                      "confirmed friend whose sharing policy "
                                      "grants fetch access."),
    "/api/v1/friends/sync": ("POST", "Compare a friend's platform against your "
                                     "library and optionally pull all missing "
                                     "games directly P2P."),
    "/api/v1/friends/transfers": ("GET", "Live status and progress of active "
                                         "and recent P2P friend transfers."),
    "/api/v1/friends/transfers/cancel": ("POST", "Cancel one or all active/queued "
                                                 "P2P friend transfers."),
    "/api/v1/friends/transfers/retry": ("POST", "Retry a failed P2P friend transfer, "
                                                "resuming from the files already received."),
    "/api/v1/friends/emulators": ("GET", "List the emulator packages a linked ROMarr "
                                         "shares, marked installed and fitting this computer."),
    "/api/v1/friends/emulators/install": ("POST", "Copy one (or every missing) emulator package "
                                                  "from a linked ROMarr, verify it and install it here."),
    "/api/v1/friends/emulators/source": ("POST", "Choose the linked ROMarr that missing emulators "
                                                 "and BIOS are copied from, and whether copied games "
                                                 "are set up ready to play."),
    "/api/v1/saves": ("GET", "Save sync status: whether it is on, the save and state "
                             "folders, linked ROMarrs and RomM taking part, the last "
                             "result and the backups kept before any save was replaced."),
    "/api/v1/saves/settings": ("POST", "Turn save sync on or off for this device and choose "
                                       "its saves folder, states folder, RomM and shared folder."),
    "/api/v1/saves/sync": ("POST", "Sync game saves now with every linked ROMarr, RomM and "
                                   "shared folder this device takes part with."),
    "/api/v1/saves/restore": ("POST", "Put back a save from its backup; the save it replaces "
                                      "is backed up first."),
    "/api/v1/peer/saves": ("GET", "Peer-facing save sync: list this ROMarr's saves and states, "
                                  "or download one; PUT stores one, backing up what it "
                                  "replaces. Requires peer id + token and the owner's "
                                  "permission to keep saves here."),
    "/api/v1/peer/emulators-folder": ("POST", "Choose this server's emulators folder shared "
                                              "with friends allowed to install emulators."),
    "/api/v1/peer/bios-folder": ("POST", "Choose the BIOS folder, such as a network share with "
                                         "one folder per platform. Missing BIOS files are copied "
                                         "from it when a system is set up, and it is shared with "
                                         "friends allowed emulators and BIOS."),
    "/api/v1/ecosystem": ("GET", "The projects ROMarr stands on: library "
                                 "servers, players, indexers, DAT databases "
                                 "-- repo, site and install command for each."),
    "/api/v1/audit": ("GET", "Verify the existing library against your DATs, "
                             "one platform at a time: POST {platform} starts, "
                             "GET polls — verified / bad-dump / unknown "
                             "counts plus byte-identical duplicates."),
    "/api/v1/system/apikey": ("GET", "The API key, for the Settings page. "
                                     "Authenticated, unlike safe_settings "
                                     "which exists to strip credentials."),
    "/api/v1/device-pairing/qr": ("POST", "Render an address-only device invitation as a QR matrix. "
                                 "Input {address} is an HTTPS origin. Credentials are never included."),
    "/api/v1/totp/enroll": ("POST", "Generate a TOTP secret and backup "
                                    "codes; two-factor gates sign-in from "
                                    "then on."),
    "/api/v1/totp/disable": ("POST", "Turn two-factor off."),
    "/api/v1/metadataprovider": ("GET", "Configured metadata providers, "
                                        "credentials masked."),
    "/api/v1/metadataprovider/schema": ("GET", "Provider types and their "
                                               "fields, for the editor."),
    "/api/v1/metadataprovider/test": ("POST", "Look up a known title through "
                                              "a provider config to prove "
                                              "the key works."),
    "/api/v1/launchers": ("GET", "Games the launchers installed on this "
                                 "machine know about — Steam, Epic, GOG "
                                 "Galaxy, Battle.net, EA. No credentials."),
    "/api/v1/connect/sources": ("GET", "Stores that issue a token from a "
                                       "signed-in page, and which page."),
    "/api/v1/connect/steam": ("GET", "Start Steam's OpenID sign-in. Redirects "
                                     "the browser to Steam."),
    "/api/v1/connect/steam/return": ("GET", "Steam's OpenID return. Verifies "
                                            "the assertion with Steam and "
                                            "connects the library."),
    "/api/v1/launchers/connect": ("POST", "Scan this machine's launchers and "
                                          "save the result as an import list."),
    "/api/v1/openapi.json": ("GET", "This document."),
    "/api/v1/webhook/ggrequestz": ("POST", "Inbound request, GG Requestz shape."),
    "/api/search": ("GET", "Search every configured indexer."),
    "/api/import": ("POST", "Import a finished download."),
    "/api/v1/command": ("POST", "Run a task such as search, import or refresh. ApplyPluginUpdates accepts a request_id and "
                                "a target object mapping installed plugin slugs to their verified commit IDs."),
    "/api/v1/log": ("GET", "Recent log lines."),
    "/api/v1/release/grab": ("POST", "Grab a specific release from an "
                                     "interactive search."),
    "/api/v1/indexer": ("GET", "Configured indexers, with keys masked."),
    "/api/v1/indexer/test": ("POST", "Test one indexer's connection."),
    "/api/v1/downloadclient": ("GET", "Configured download clients."),
    # Counted, not stated: this said "five" while there were eight, and would
    # have said eight the moment a ninth landed. A description that drifts is
    # the thing this file exists to prevent.
    "/api/v1/downloadclient/schema": ("GET", "Every download client type and "
                                             "its fields: torrent and usenet "
                                             "daemons, debrid and cloud "
                                             "services, watched-folder "
                                             "blackholes, direct HTTP and "
                                             "browser."),
    "/api/v1/downloadclient/test": ("POST", "Test one client's connection."),
    "/api/v1/downloadclient/browser": ("GET", "Whether the headless-browser "
                                              "download lane can run here, "
                                              "and the reason when it cannot. "
                                              "The lane opens a site's real "
                                              "page and clicks its real "
                                              "download control, for sites "
                                              "whose file is behind a form "
                                              "POST or a JS-built link; it "
                                              "refuses CAPTCHAs, bot-detection "
                                              "challenges, header spoofing and "
                                              "logins, and reports such sites "
                                              "as unavailable instead."),
    "/api/v1/emulators": ("GET", "Searchable, paginated emulator catalog and installed portable builds."),
    "/api/v1/emulators/resources": ("GET", "Browse source directories, browser portals and preservation references."),
    "/api/v1/emulators/forks": ("GET", "Browse and retain a page of public upstream forks."),
    "/api/v1/emulators/cores": ("GET", "Search all upstream libretro core metadata."),
    "/api/v1/emulators/cores/readiness": ("GET", "Check required core firmware file presence."),
    "/api/v1/emulators/cores/install": ("POST", "Install an official host core with CRC32 verification and configured scanning."),
    "/api/v1/emulators/cores/configure": ("POST", "Create a dedicated RetroArch configuration and save directories."),
    "/api/v1/emulators/release": ("GET", "Check the selected emulator's official release assets."),
    "/api/v1/emulators/install": ("POST", "Verify, scan and install a portable emulator on the ROMarr host."),
    "/api/v1/emulators/auto-install": ("POST", "Automatically install the best host-compatible build of an emulator."),
    "/api/v1/emulators/plug-and-play": ("POST", "One-click plug-and-play setup configuring Cartridge and recommended emulators."),
    "/api/v1/systems/readiness": ("GET", "Report play-readiness, emulator choices, BIOS status and configured directories for all systems."),
    "/api/v1/systems/setup": ("POST", "One-click install and preconfigure an emulator and quality preset for a system."),
    "/api/v1/systems/preset": ("POST", "Apply or update an out-of-the-box emulator configuration preset for a system."),
    "/api/v1/systems/launch": ("POST", "Launch a local ROM file with its preconfigured emulator."),
    "/api/v1/systems/directories": ("POST", "Save custom BIOS, saves and emulator directories."),
    "/api/v1/systems/autofind": ("POST", "Scan configured and common OS folders to auto-discover emulators and BIOS files."),
    "/api/v1/storefronts": ("GET", "List PC storefronts (GOG, Epic, Steam, Battle.net, EA, Ubisoft, Amazon) and connection status."),
    "/api/v1/storefronts/games": ("GET", "List owned and locally installed PC games across connected storefronts."),
    "/api/v1/storefronts/auth-url": ("GET", "Get the official sign-in URL and instructions for a PC storefront."),
    "/api/v1/storefronts/auth": ("POST", "Authenticate a PC storefront using an authorization code or API key."),
    "/api/v1/storefronts/logout": ("POST", "Clear stored credentials for a PC storefront."),
    "/api/v1/storefronts/install": ("POST", "Install a game from a connected PC storefront."),
    "/api/v1/storefronts/launch": ("POST", "Launch a game from a connected PC storefront."),
    "/api/v1/agent/capabilities": ("GET", "Report local execution agent host OS, ready systems and connected storefronts."),
    "/api/v1/agent/execute": ("POST", "Dispatch a validated local or remote setup, preset, storefront or launch action."),
    "/api/v1/backends/wine/status": ("GET", "Check Linux Wine/Proton/umu-launcher availability and managed prefixes."),
    "/api/v1/backends/wine/prefix": ("POST", "Create an isolated Linux Wine/Proton prefix using a preconfigured recipe."),
    "/api/v1/backends/wine/launch": ("POST", "Launch a Windows executable inside a managed Linux Wine/Proton prefix."),
    "/api/v1/backends/proxmox/vm": ("POST", "List, inspect, start, stop or clone Proxmox VE Windows Gaming VMs."),
    "/api/v1/cartridge/status": ("GET", "Check Cartridge player installation and available platforms."),
    "/api/v1/cartridge/install": ("POST", "Auto-install the verified portable Cartridge player."),
    "/api/v1/cartridge/launch": ("POST", "Launch Cartridge player paired with ROMarr."),
    "/api/v1/security/inspect": ("POST", "Inspect an explicitly selected shared file with MWM or Arkana."),
    "/api/v1/downloadclient/mdm": ("GET", "Availability of the external "
                                          "Mister Download Manager CLI for "
                                          "standalone torrent and accelerated "
                                          "HTTP downloads."),
    "/api/v1/downloadclient/mdm/install": ("POST", "Download, SHA-256 verify, "
                                                   "and install the companion "
                                                   "Mister Download Manager "
                                                   "binaries locally."),
    "/api/v1/game/patch": ("POST", "Apply an IPS, BPS or UPS patch to a cached local folder game; specify id, library_id or source, filename, data (base64) or beside=true, and base_sha256 for IPS. Optional expected_retroachievements_hash refuses to write unless the patched SNES ROM has that RetroAchievements hash; with fetch=true instead of filename and data, ROMarr downloads the patch RetroAchievements lists for that hash. Writes a new sibling without overwriting."),
    "/api/v1/game/nfo": ("GET", "Read a bounded same-stem NFO for a cached local folder game; unsupported platforms fail closed."),
    "/api/v1/library": ("GET", "Configured library servers."),
    "/api/v1/library/schema": ("GET", "Library backend types and their fields."),
    "/api/v1/library/config": ("GET", "One library's stored configuration."),
    "/api/v1/media/books": ("GET", "Aggregate books, comics, tabletop RPGs, and game manuals across Komga, Jellyfin, and ROMarr."),
    "/api/v1/media/music": ("GET", "Aggregate music albums and playable soundtrack tracks across Plex and Jellyfin."),
    "/api/v1/media/cover": ("GET", "Proxy a cover thumbnail from a configured Komga, Plex, or Jellyfin server."),
    "/api/v1/media/manual": ("GET", "Serve a discovered local game manual PDF from a configured library root."),
    "/api/v1/media/stream": ("GET", "Proxy a playable audio stream (with Range support) from a configured Plex or Jellyfin server."),
    "/api/v1/library/test": ("POST", "Test one library server."),
    "/api/v1/library/scrape": ("POST", "Box art and metadata for a Folder or RetroBat library (`library` = its id). Without `apply` it previews from disk and spends no provider quota; with `apply` it starts a background run (`limit` games, default 200) that never overwrites existing media or gamelist fields."),
    "/api/v1/library/scrape/status": ("GET", "Progress of the current or last media scrape."),
    "/api/v1/backlog": ("GET", "List play-status backlog entries and counts. never_played=1 filters to entries without logged play time."),
    "/api/v1/backlog/browser-play": ("POST", "Start, pulse or close an opt-in visible EmulatorJS play lease for a known RomM game."),
    "/api/v1/backlog/roulette": ("GET", "Spin Backlog Roulette to pick a random unplayed game from the library."),
    "/api/v1/backlog/insights": ("GET", "Backlog completion stats, 6-month burn-down, play-time streak, and explainable recommended-next picks."),
    "/api/v1/pc-intel": ("GET", "Zero-key ProtonDB and PCGamingWiki lookup links for a game title; pass live=1 for cached ProtonDB tier and Steam Deck Verified status."),
    "/api/v1/repairs": ("GET", "Repair cases: library files RetroAchievements does not support and the supported releases that would replace them, from ROMarr's own check and the saved RAChecker handoff, each with its state and recent History. With RetroAchievements compatibility off, answers {\"enabled\": false, \"cases\": []} without checking anything."),
    "/api/v1/repairs/handoff": ("POST", "Save a version 1 RAChecker handoff (up to 4 MiB of JSON) for the repairs page; its files are matched to the library by RetroAchievements hash."),
    "/api/v1/repairs/handoff/clear": ("POST", "Forget the saved RAChecker handoff."),
    "/api/v1/repairs/remove-copy": ("POST", "For a case (key) whose supported copy is already in the same library: delete the case's own unsupported file through the verified retire path, never the supported copy, and end any replacement request pointing at it. Refused (409) for any other case, or while RetroAchievements compatibility is off."),
    "/api/v1/repairs/repair": ("POST", "Repair one case (key) with one of its releases (hash): an unpatched release is searched for; a patched one is built from its clean base, patched in place in a folder library or downloaded and patched on import. The old file is deleted only after the new one has the exact hash. Refused (409) while RetroAchievements compatibility is off."),
    "/api/v1/upgrades/revisions": ("GET", "Scan the library for ROM tier and revision upgrade opportunities (Beta/Proto -> Retail, Rev 1 -> Rev 2). With retroachievements=1, RetroAchievements compatibility on, and the server's RetroAchievements key, a file RetroAchievements supports is kept and an unsupported one gets the supported release the criteria rank first as target_release."),
    "/api/v1/upgrades/compare": ("GET", "Compare two ROM filenames to check whether a candidate is a strict quality or revision upgrade. With platform and game (a RetroAchievements game ID or link), RetroAchievements support decides: a supported release is never advised away."),
    "/api/v1/doctor/scan": ("GET", "Run a read-only Library Doctor health and storage savings audit (broken CUE/GDI/M3U/M3U8 sets, empty files, duplicates, CHD/RVZ savings)."),
    "/api/v1/hub/status": ("GET", "Whether ROM Hub is installed and reachable, plus connection status for the optional Discord bot."),
    "/api/v1/moonlight": ("GET", "The configured Moonlight host (Wolf, "
                                 "Sunshine or Steam Headless): whether it "
                                 "answers, its app list if readable, which "
                                 "platforms that app list proves, and any "
                                 "clients waiting to pair."),
    "/api/v1/moonlight/pin": ("POST", "Relay a pairing PIN to the Moonlight "
                                      "host. The PIN comes from the user's "
                                      "own Moonlight client and cannot be "
                                      "generated here; a 200 means the host "
                                      "accepted the submission, not that the "
                                      "client paired."),
}

#: Served, but deliberately undescribed: internal or legacy aliases whose
#: presence in a public contract would imply support they do not have.
UNDOCUMENTED: set[str] = {
    "/api/v1/hub/host-companion",  # Prototype browser route; direct loopback HTTPS only.
    # Browser-only preview: a local-play session cookie over loopback HTTPS;
    # API keys and Authorization headers are refused, so it is no API contract.
    "/api/v1/systems/romm-on-demand",
}


def served_routes(source: str | None = None) -> set[str]:
    """Every path `app.py` compares against, read from the source."""
    if source is None:
        source = (pathlib.Path(__file__).with_name("app.py")
                  .read_text(encoding="utf-8"))
    found = set(re.findall(r'route\.path == "(/[^"]*)"', source))
    # `route.path in ("/a", "/b")` is the other form the router uses, and
    # missing it made a served endpoint look undocumented in one direction
    # and undescribed in the other -- the first run of the drift test caught
    # exactly that with /api/v1/webhook.
    for group in re.findall(r'route\.path in \(([^)]*)\)', source):
        found.update(re.findall(r'"(/[^"]*)"', group))
    if "return self._guard(lambda: self._account_route(" in source:
        found.update((account_roles.ACCOUNT, account_roles.INBOX, account_roles.LIBRARY,
                      account_roles.DOWNLOAD, account_roles.KEYS, "/api/v1/account-platforms"))
    if 'route.path.startswith("/api/v1/cloud/")' in source:
        # Cloud storage dispatches through cloud_routes, which lists its paths.
        from .cloud_routes import GET_PATHS, POST_PATHS
        found.update(GET_PATHS + POST_PATHS)
    if 'route.path.startswith("/api/v1/targets/")' in source:
        # The send-to targets dispatch through targets_routes, which lists its paths.
        from .targets_routes import GET_PATHS as TARGET_GET, POST_PATHS as TARGET_POST
        found.update(TARGET_GET + TARGET_POST)
    if 'route.path.startswith("/api/v1/handheld/")' in source:
        # Handheld Sync dispatches through handheld_routes, which lists its paths.
        from .handheld_routes import GET_PATHS as HANDHELD_GET, POST_PATHS as HANDHELD_POST
        found.update(HANDHELD_GET + HANDHELD_POST)
    return found


def _operation(path: str, method: str, summary: str) -> dict:
    return {
        method.lower(): {
            "summary": summary,
            "operationId": (method.lower()
                            + re.sub(r"[^a-zA-Z0-9]+", "_", path).title()
                            .replace("_", "")),
            "responses": {
                "200": {"description": "OK"},
                "401": {"description": "Missing or wrong credential."},
                "429": {"description": "Rate limited. Retry-After says when."},
            },
        }
    }


def _guide_contracts(paths: dict) -> None:
    """Describe the guide's small JSON inputs and outcomes for API clients."""
    inputs = {
        "/api/v1/setup/complete": (
            {"mode": {"type": "string", "enum": ["organize", "download"],
                      "default": "organize"},
             "profile": {"type": "string", "enum": ["lite", "full"]},
             "automatic_downloads": {"type": "boolean"}}, []),
        "/api/v1/setup/dats": (
            {"directory": {"type": "string", "minLength": 1,
                           "description": "DAT folder as seen by the ROMarr process."}},
            ["directory"]),
        "/api/v1/hub/source/install": (
            {"url": {"type": "string", "format": "uri",
                     "description": "HTTPS repository on an allowed plugin source host."}},
            ["url"]),
    }
    for path, (properties, required) in inputs.items():
        operation = paths[path]["post"]
        operation["requestBody"] = {
            "required": bool(required),
            "content": {"application/json": {"schema": {
                "type": "object", "properties": properties, "required": required,
            }}},
        }
        if required:
            operation["responses"]["400"] = {
                "description": "The folder or repository is invalid; error explains the fix."}
    paths["/api/v1/hub/source/install"]["post"]["responses"]["500"] = {
        "description": "ROM Hub could not install the plugin; error contains the reason."}
    checklist_row = {
        "type": "object",
        "properties": {
            "id": {"type": "string"}, "name": {"type": "string"},
            "type": {"type": "string"}, "enabled": {"type": "boolean"},
        },
        "required": ["id", "name", "type", "enabled"],
        "additionalProperties": False,
    }
    paths["/api/v1/setup/status"]["get"]["responses"]["200"] = {
        "description": "Safe setup checklist; connection credentials are never returned.",
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "suggested": {"type": "boolean"}, "dismissed": {"type": "boolean"},
                "mode": {"type": "string", "enum": ["organize", "download"]},
                "library_path": {"type": "string"}, "dat_path": {"type": "string"},
                "dat_loaded": {"type": "integer"}, "dat_games": {"type": "integer"},
                "hub_available": {"type": "boolean"},
                "ggrequestz_configured": {"type": "boolean", "description":
                    "GG Requestz service link is configured; webhook delivery is not checked."},
                **{key: {"type": "array", "items": checklist_row}
                   for key in ("libraries", "download_clients", "indexers")},
            },
        }}},
    }


def spec(version: str = "0.0.0", *, base_url: str = "") -> dict:
    """The document served at /api/v1/openapi.json."""
    paths: dict[str, dict] = {}
    for path in sorted(DESCRIPTIONS):
        method, summary = DESCRIPTIONS[path]
        paths[path] = _operation(path, method, summary)
    for route, method, summary in (
        (account_roles.INBOX, "POST", "Submit a request from a member or request-only account."),
        (account_roles.INBOX, "PUT", "Record an owner's approval or decline for an account request."),
        (account_roles.INBOX, "DELETE", "Remove an account request as the owner."),
        (account_roles.KEYS, "POST", "Create a 24-hour personal key from an OIDC session."),
        (account_roles.KEYS, "DELETE", "Revoke a personal key by ID."),
    ):
        paths[route].update(_operation(route, method, summary))
    paths["/api/v1/game/manual"].update(_operation(
        "/api/v1/game/manual", "POST",
        "Attach or clear a manual for a game: {platform,id,library_id?,source?,kind:local|link|archive|clear,name?,url?,identifier?}."))
    paths["/api/v1/game/manual/pdf"]["get"]["responses"]["200"]["content"] = {
        "application/pdf": {"schema": {"type": "string", "format": "binary"}}}
    cover = paths["/api/v1/library/cover"]["get"]
    cover["parameters"] = [
        *cover.get("parameters", []),
        {"name": "key", "in": "query", "required": True,
         "schema": {"type": "string", "pattern": "^[0-9a-f]{20}$"},
         "description": "The opaque key from a folder game's `cover` URL."},
        {"name": "v", "in": "query", "schema": {"type": "string"},
         "description": "Cache buster: the art's modification time."},
    ]
    cover["responses"]["200"]["content"] = {
        kind: {"schema": {"type": "string", "format": "binary"}}
        for kind in ("image/png", "image/jpeg", "image/gif", "image/webp")}
    cover["responses"]["404"] = {"description": "No cover for this key."}
    paths["/api/v1/tag"].update(_operation(
        "/api/v1/tag", "POST", "Add or remove tag labels on one id or up to 500 ids from a Games selection. Use tag_id from a game row; add and remove are arrays of labels."))
    paths["/api/v1/game"]["get"]["parameters"] = [
        *paths["/api/v1/game"]["get"].get("parameters", []),
        {"name": "tag", "in": "query", "schema": {"type": "string"},
         "description": "Only return games with this tag."},
    ]
    paths["/api/v1/mcp"].update(_operation(
        "/api/v1/mcp", "POST", "Stateless MCP JSON-RPC initialize, ping, tools/list and tools/call. Requires an explicit API-key header even when REST auth is disabled."))
    paths["/api/v1/mcp"]["post"]["requestBody"] = {
        "required": True, "content": {"application/json": {"schema": {"type": "object"}}}}
    paths["/api/v1/peer/saves"].update(_operation(
        "/api/v1/peer/saves", "PUT",
        "Peer-facing save sync: store one save or save state here (?path=saves/...|states/..., "
        "&mtime=). The body is the file. X-Save-Sha256 is its hash; X-Save-Expected is the hash "
        "the sender last saw here (empty for none). The copy replaced is backed up first. "
        "Needs a linked peer allowed to keep saves here."))
    paths["/api/v1/peer/saves"]["put"]["requestBody"] = {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}
    # Peer-facing: a linked ROMarr signs these with its peer id and token,
    # not with this ROMarr's API key.
    peer_security = [{"PeerId": [], "PeerToken": []}]
    save_path = {"name": "path", "in": "query",
                 "description": "saves/... or states/..., relative to this ROMarr's save folders.",
                 "schema": {"type": "string"}}
    paths["/api/v1/peer/saves"]["get"]["security"] = peer_security
    paths["/api/v1/peer/saves"]["get"]["parameters"] = [
        {"name": "download", "in": "query",
         "description": "1 to download the file named by path instead of listing.",
         "schema": {"type": "string", "enum": ["1"]}},
        save_path,
    ]
    paths["/api/v1/peer/saves"]["put"]["security"] = peer_security
    paths["/api/v1/peer/saves"]["put"]["parameters"] = [
        {**save_path, "required": True},
        {"name": "mtime", "in": "query", "description": "When the sender's copy last changed, Unix seconds.",
         "schema": {"type": "number"}},
        {"name": "X-Save-Sha256", "in": "header",
         "description": "SHA-256 of the body; the upload is refused when it does not match.",
         "schema": {"type": "string"}},
        {"name": "X-Save-Expected", "in": "header",
         "description": "SHA-256 the sender last saw here, empty when it saw none.",
         "schema": {"type": "string"}},
    ]
    paths["/api/v1/peer/saves"]["put"]["responses"].update({
        "400": {"description": "Bad path, damaged or incomplete file."},
        "403": {"description": "This peer may not keep saves here."},
        "409": {"description": "The save here changed since the sender last looked; nothing was replaced."},
        "413": {"description": "Larger than 128 MB."},
    })
    paths["/api/v1/backlog/journal"].update(_operation(
        "/api/v1/backlog/journal", "POST", "Add a play journal entry: {title, platform} or {game_key}, played_on (YYYY-MM-DD, default today), minutes (0-1440) and note. A note or a play time is required."))
    paths["/api/v1/backlog/screenshot"].update(_operation(
        "/api/v1/backlog/screenshot", "POST", "Upload a screenshot for a game: {title, platform} or {game_key}, caption, and data as base64 PNG, JPEG, WebP or GIF of at most 8 MB."))
    paths["/api/v1/lancache/prefill"].update(_operation(
        "/api/v1/lancache/prefill", "POST", "Start a prefill run in the background with the saved mode and OS: {provider: steam|epic|battlenet|all}, where all runs every configured program in turn ({dry_run: true} returns the commands without running them). 400 when the program is not set up, 409 while a run is going."))
    paths["/api/v1/themes"].update(_operation(
        "/api/v1/themes", "POST", "Save a theme of your own, replacing one with the same id ({theme}); check one without saving ({theme, check: true}); get it back with unreadable text colours moved to the nearest readable shade, without saving ({theme, fix: true}, which also lists the changed tokens); or delete one ({id, delete: true}). A theme holds only colours, a base mode, a radius name and optional font, look and texture words, and text must clear WCAG contrast; a refused theme returns 400 with every problem listed, each contrast problem naming a colour that would pass."))
    paths["/api/v1/discover/saved"].update(_operation(
        "/api/v1/discover/saved", "POST", "Save a Discover filter under a name, replacing one of the same name ({name, filter}), or delete one ({name, delete: true}). Returns the new list."))
    paths["/api/v1/search/bulk"].update(_operation(
        "/api/v1/search/bulk", "POST", "Search many games again in the background, one at a time: {scope}, one of queue-failed (failed Queue rows; failed imports are imported again), wanted-failed (monitored Wanted games with a failed attempt) or wanted-selected (with items, up to 5000 {game, platform} objects on Wanted). One job runs at a time."))
    paths["/api/v1/queue/import-plan"].update(_operation(
        "/api/v1/queue/import-plan", "GET", "Read-only payload preview for a completed queue item; returns grouped companions, excluded extras, sizes and an approval token."))
    paths["/api/v1/queue/import-plan"]["get"]["parameters"] = [
        {"name": "id", "in": "query", "required": False,
         "description": "The row's id from GET /api/v1/queue. Give this or index; id wins.",
         "schema": {"type": "string"}},
        {"name": "index", "in": "query", "required": False,
         "description": "The row's position, for clients written before rows had ids. "
                        "It can name another row once the queue changes.",
         "schema": {"type": "integer", "minimum": 0}}]
    paths["/api/v1/hub/exo2romm"].update(_operation(
        "/api/v1/hub/exo2romm", "POST",
        "Preview or run eXo2romm eXoDOS-to-RomM ZIP repackaging (crediting derkommutator/eXo2romm)."))
    paths["/api/v1/hub/exo2romm"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "input_paths": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                    "description": "One or more eXoDOS .zip file paths or folders containing .zip archives.",
                },
                "dos_dir": {
                    "type": "string",
                    "description": "eXoDOS !dos template folder containing <top>/dosbox.conf.",
                },
                "output_dir": {
                    "type": "string",
                    "description": "Target RomM DOS output directory for repackaged zips.",
                },
                "error_log": {
                    "type": "string",
                    "description": "Optional error log file path override.",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": True,
                    "description": "When true (default), validate archives and preview rewritten dosbox.conf without writing files.",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, replace existing output archives instead of skipping them.",
                },
            },
            "required": ["input_paths"],
        }}},
    }
    paths["/api/v1/hub/exo2romm"]["post"]["responses"]["400"] = {
        "description": "Invalid request payload or all input archives failed processing.",
    }
    paths["/api/v1/hub/compressatorium"].update(_operation(
        "/api/v1/hub/compressatorium", "POST",
        "Save the Compressatorium plugin's service address and/or API key. "
        "The key goes to ROM Hub's secret store; COMPRESSATORIUM_URL still wins when set."))
    paths["/api/v1/hub/compressatorium"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string",
                        "description": "http(s) base address, for example http://compressatorium:8080. "
                                       "An empty string clears it; omit to leave it unchanged."},
                "api_key": {"type": "string", "format": "password",
                            "description": "Replaces the saved key; omit to leave it unchanged."},
                "clear_api_key": {"type": "boolean", "default": False,
                                  "description": "Delete the saved key."},
            },
        }}},
    }
    paths["/api/v1/hub/compressatorium"]["post"]["responses"]["400"] = {
        "description": "The plugin is not installed, or the address cannot be used.",
    }
    paths["/api/v1/hub/mdm"].update(_operation(
        "/api/v1/hub/mdm", "POST",
        "Save the Mister Download Manager plugin's settings. The API token goes to "
        "ROM Hub's secret store. Omitted fields are left unchanged; the whole result "
        "is validated before anything is written."))
    paths["/api/v1/hub/mdm"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["", "cli", "remote"],
                         "description": "cli or remote; an empty string unsets it, "
                                        "and each MDM client keeps its own settings."},
                "remote_url": {"type": "string",
                               "description": "Remote mode: https:// base address (plain "
                                              "HTTP only to localhost)."},
                "api_token": {"type": "string", "format": "password",
                              "description": "Replaces the saved token; omit to leave it unchanged."},
                "clear_api_token": {"type": "boolean", "default": False,
                                    "description": "Delete the saved token."},
                "connections": {"type": ["integer", "string"], "minimum": 1, "maximum": 128,
                                "description": "Parallel HTTP range connections for direct downloads."},
                "category": {"type": "string",
                             "enum": ["", "programs", "compressed", "documents", "music",
                                      "videos", "other"],
                             "description": "MDM category in Remote mode; empty for none."},
            },
        }}},
    }
    paths["/api/v1/hub/mdm"]["post"]["responses"]["400"] = {
        "description": "The plugin is not installed, or a setting cannot be used.",
    }
    paths["/api/v1/chat/config"].update(_operation(
        "/api/v1/chat/config", "POST",
        "Save chat agent settings. A blank or masked api_key leaves the saved key unchanged."))
    paths["/api/v1/chat/config"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"},
                "provider": {"type": "string", "enum": ["ollama", "openai", "anthropic"]},
                "base_url": {"type": "string", "description": "http(s) base URL; empty uses the provider default."},
                "model": {"type": "string"},
                "api_key": {"type": "string", "format": "password",
                            "description": "Replaces the saved key; blank or masked leaves it unchanged."},
                "clear_api_key": {"type": "boolean", "default": False},
                "tool_mode": {"type": "string", "enum": ["auto", "native", "json"]},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 12},
                "max_tokens": {"type": "integer", "minimum": 128, "maximum": 8192},
                "token_budget": {"type": "integer", "minimum": 1000, "maximum": 200000},
            },
        }}},
    }
    paths["/api/v1/chat/config"]["post"]["responses"]["400"] = {
        "description": "A setting is out of range or the base URL cannot be used.",
    }
    paths["/api/v1/chat/history"].update(_operation(
        "/api/v1/chat/history", "DELETE", "Clear this user's chat agent conversation."))
    paths["/api/v1/chat"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object", "required": ["message"],
            "properties": {"message": {"type": "string", "maxLength": 4000}},
        }}},
    }
    paths["/api/v1/chat/confirm"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object", "required": ["id", "approve"],
            "properties": {"id": {"type": "string"}, "approve": {"type": "boolean"}},
        }}},
    }
    paths["/api/v1/arcade-punks/search"]["get"]["parameters"] = [
        {"name": "q", "in": "query", "required": True, "schema": {"type": "string"},
         "description": "Words from an Arcade Punks post title."},
        {"name": "limit", "in": "query", "required": False,
         "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}},
    ]
    paths["/api/v1/release/push"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["download_url", "platform"],
            "properties": {
                "download_url": {"type": "string", "maxLength": 8192,
                                 "description": "A magnet: link or an http(s) URL, with no "
                                                "spaces or control characters."},
                "platform": {"type": "string", "description": "ROMarr platform slug to import into."},
                "title": {"type": "string",
                          "description": "Release title. Defaults to the URL's file name or "
                                         "the magnet's dn, case kept."},
                "game": {"type": "string", "description": "Game name for Queue and History. "
                                                          "Defaults to the title."},
                "size": {"type": "integer", "minimum": 0, "maximum": 4398046511104,
                         "description": "Size in bytes, when known."},
                "protocol": {"type": "string", "enum": ["direct", "hoster", "torrent", "usenet"],
                             "description": "Optional protocol override. When omitted, ROMarr infers "
                                            "it from the URL path or signed response-content-disposition."},
            },
        }}},
    }
    paths["/api/v1/release/push"]["post"]["responses"]["400"] = {
        "description": "The link or platform was refused, no download client can take it "
                       "(a failed Queue row records that), or the client refused it.",
    }
    paths["/api/v1/arcade-punks/grab"]["post"]["requestBody"] = {
        "required": True,
        "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["url"],
            "properties": {
                "url": {"type": "string",
                        "description": "https://arcade-punks.com/arcadepunks/<YYYY-MM>/nzb/<name>.zip, "
                                       ".../torrent/<name>.torrent, a mega.nz file or folder link "
                                       "with its #key, or a rapidgator.net file or folder link."},
                "game": {"type": "string", "description": "Name for the queue and history rows."},
                "platform": {"type": "string",
                             "description": "ROMarr platform to import into. Empty for a whole build."},
            },
        }}},
    }
    paths["/api/v1/arcade-punks/grab"]["post"]["responses"]["400"] = {
        "description": "The link is not one ROMarr accepts, no client can take it, or the client refused it.",
    }
    pull_requests = paths["/api/v1/update/prs"]["get"]
    pull_requests["parameters"] = [
        {"name": "page", "in": "query", "required": False,
         "schema": {"type": "integer", "default": 1, "minimum": 1, "maximum": 999999}}]
    pull_requests["responses"]["200"] = {
        "description": "A page of open pull requests.",
        "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["items", "next_page"],
            "properties": {
                "items": {"type": "array", "items": {"type": "object"}},
                "next_page": {"type": ["integer", "null"],
                              "description": "Page to request next, or null at the end."},
            },
        }}},
    }
    preview_responses = paths["/api/v1/update/pr-preview/check"]["get"]["responses"]
    preview_responses["409"] = {"description": "The installed build has no comparable pull request ref."}
    preview_responses["502"] = {"description": "GitHub did not return usable pull request metadata."}
    preview_responses["503"] = {"description": "ROMarr could not save the completed preview check."}
    lxc_check = paths["/api/v1/update/lxc/check"]["post"]
    lxc_check["requestBody"] = {"required": True, "content": {"application/json": {"schema": {
        "type": "object",
        "required": ["channel"],
        "properties": {
            "channel": {"type": "string", "enum": ["stable", "rc", "beta", "alpha", "nightly"]},
            "check_id": {"type": "string",
                         "description": "Optional current Check Now receipt for the exact tagged update."},
        },
    }}}}
    lxc_check["responses"]["409"] = {
        "description": "No official build is available for the requested channel, or the check could not be completed.",
        "content": {"application/json": {"schema": {
            "type": "object",
            "required": ["ok", "error"],
            "properties": {
                "ok": {"type": "boolean", "enum": [False]},
                "error": {"type": "string"},
                "code": {
                    "type": "string",
                    "enum": ["no_channel_build"],
                    "description": "Present when the requested channel has no eligible official build.",
                },
            },
        }}},
    }
    widget = paths["/api/v1/widget"]["get"]
    widget["security"] = [{"ApiKey": []}]
    widget["responses"]["200"]["content"] = {"application/json": {"schema": {
        "type": "object",
        "required": ["games", "wanted", "queued", "failed", "last_import"],
        "properties": {
            "games": {"type": ["integer", "null"], "minimum": 0},
            "wanted": {"type": "integer", "minimum": 0},
            "queued": {"type": "integer", "minimum": 0},
            "failed": {"type": "integer", "minimum": 0},
            "last_import": {"type": ["string", "null"], "format": "date-time"},
        },
    }}}
    _guide_contracts(paths)
    paths["/api/v1/doctor/scan"]["get"]["responses"]["200"]["description"] = "Scan results across distinct enabled library folders (the default folder when no libraries are configured or an enabled library has an empty path), with a shared scan limit. When roots is present, each entry records path, coverage_complete, ok, files_checked (null if unavailable), and any error. The legacy broken_cues count/list covers CUE sheets; broken_descriptors covers GDI and M3U/M3U8 missing references. If coverage_complete is false, the scan did not cover every source; duplicate and compression estimates and compression_review_file_count are null, and their examples are empty until disc ownership can be established. compression_review_files lists up to 200 large BIN, IMG, MDF and NRG files not accounted for by a CUE or GDI disc set. Their extensions do not establish compatibility, and their sizes are excluded from savings estimates."

    return {
        "openapi": VERSION,
        "info": {
            "title": "ROMarr",
            "version": version,
            "description": (
                "The *arr for games. Request a ROM, ROMarr finds it, grabs "
                "it, verifies it against a No-Intro or Redump DAT, and files "
                "it into your library.\n\n"
                "Every endpoint except `/`, `/api/health` and `/api/v1/login` "
                "requires a credential: `X-Api-Key`, `Authorization: Bearer`, "
                "or `?apikey=`."
            ),
            "license": {"name": "MIT"},
        },
        "servers": [{"url": base_url or "http://localhost:6868"}],
        "components": {
            "securitySchemes": {
                "ApiKey": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
                "Bearer": {"type": "http", "scheme": "bearer"},
                "PeerId": {"type": "apiKey", "in": "header", "name": "X-Peer-Id",
                           "description": "A linked ROMarr's peer id (peer-facing endpoints)."},
                "PeerToken": {"type": "apiKey", "in": "header", "name": "X-Peer-Token",
                              "description": "The token for that peer id (peer-facing endpoints)."},
            }
        },
        "security": [{"ApiKey": []}, {"Bearer": []}],
        "paths": paths,
    }
