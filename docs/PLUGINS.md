# ROM Hub plugins

Open an installed plugin in **Hub > Plugins** (or choose **Configure** in the
Capability Directory). Its **Start here** guide lists the settings and first
action ROMarr supports for that plugin. The guide does not run anything for
you; metadata edits, source sync, and downloads still use their own controls.

![ROM Hub showing 29 enabled confined plugins](img/hub-plugins.png)

**ROM Hub** is the plugin host. A **plugin** adds a source or capability: for example, searching a homebrew catalogue or looking up metadata. Installing ROMarr and installing a plugin are separate steps.

The [optional Discord bot](DISCORD.md) runs in ROMarr and can search enabled ROM Hub plugins. Set up its server, role and credentials to enable Discord commands and activity posts.

To browse every plugin next to ROMarr's built-in features, with search, filters and one-step install, open **Hub → All Capabilities**. See [Everything ROMarr can do](CAPABILITIES.md).

## Is ROM Hub already installed?

| ROMarr installation | Availability |
|---|---|
| Published amd64 or arm64 Docker image | ROM Hub and Git are included. Open **Hub → Plugins** (`/#hub`). |
| Published 32-bit ARM/armv7 Docker image | ROM Hub is not included. Use an amd64/arm64 host for plugins, or use ROMarr's indexers and normal download clients. |
| Proxmox LXC or Python source checkout | Check **Hub → Plugins**. If the host is missing, install it into the same Python environment that runs ROMarr, as below. |
| Native Windows app | The Windows ZIP includes ROM Hub. Linux seccomp confinement is unavailable on Windows. |
| Windows source helper | ROM Hub is optional. The PowerShell helper installs ROMarr's base requirements; see the command below for the additional host package. |

Two plugins come preinstalled: **Compressatorium** ([rom-hub-compressatorium](https://git.romarr.app/romarr/rom-hub-compressatorium)), which holds the address of a [Compressatorium](https://github.com/pacnpal/compressatorium) container for batch decompression and Switch compression (see [Features](FEATURES.md#batch-decompression)), and **Arcade Punks** ([rom-hub-arcade-punks](https://git.moveweight.com/BlizzHacker/rom-hub-arcade-punks)), which searches the Arcade Punks catalogue and sits beside ROMarr's downloader for their NZB, torrent, Mega and Rapidgator links (see [Arcade Punks](ARCADE-PUNKS.md)). ROMarr installs each once, the first time it starts with ROM Hub available: from a copy bundled in the Docker image, otherwise from GitHub. If you disable one, it stays disabled.

A second plugin comes preinstalled the same way: **Mister Download Manager (direct downloads)** ([rom-hub-mdm](https://git.moveweight.com/BlizzHacker/rom-hub-mdm)), which holds the settings of the two standalone download clients built on [Mister Download Manager](https://github.com/anefzaoui/misterdownloadmanager) (by anefzaoui, GPL-3.0-or-later). Its card in **Hub → Plugins** takes a mode (`cli` or `remote`), the remote URL, the API token (kept in ROM Hub's secret store), the number of connections for direct HTTP, and an optional MDM category. Once a mode is set, **Standalone Direct HTTP (MDM)** and **Standalone BitTorrent (MDM)** both use these settings, and saving either client in **Settings → Download Clients** writes its settings back to the plugin, so the two always agree. With no mode set, each client keeps its own settings. The plugin's `cores` entries also offer MDM's official release archives for Linux x86_64, Windows x86_64 and macOS, each with the SHA-256 GitHub reports for it and the release's `SHA256SUMS.txt` beside it. No MDM code is included in ROMarr or the plugin.

The top of the Plugins page reports whether plugins can run confined on your host. Installing a plugin runs third-party code with access available to the ROMarr process, so read its repository and install sources you trust.

## Plugins installed with ROMarr

A new ROMarr installs these source plugins on its first start, alongside the Compressatorium and Mister Download Manager plugins: **Archive.org**, **Homebrew** (gbdev), **libretro content**, **ScummVM freeware** and **Universal-DB**. Each was checked against its live source before it was added. They are installed once; disable any of them on the **ROM Hub** page and ROMarr leaves it disabled.

## Check for plugin updates

On installations that support plugin updates, open **System → Update** to check
installed plugins with a supported remote source. Use **Check Now** to retry a
failed check. **Update Plugins** appears when ROMarr verifies a different revision
or a move to a supported repository. Local-only plugins stay under
**Hub → Plugins**.

## Install and use a searchable plugin

1. Open **Hub → Plugins**.
2. Search by name or use the `search` capability filter. Read the description and any key requirement.
3. Click **Install**. Confirm the card shows **Enabled**; use **Enable** if needed.
4. Open **Settings → Download Clients → Add** and choose **ROM Hub**. Set a writable save/staging directory as ROMarr sees it, such as `/downloads/rom-hub` in Docker. Test and save.
5. Return to Plugins to see which sources are ready for search.

MiNERVA Archive uses qBittorrent, Standalone BitTorrent (MDM in CLI mode),
TorBox or Real-Debrid for exact-file selection. See [using MiNERVA to fill a set](COLLECTIONS.md#can-request-missing-use-minerva).
6. Use **Interactive Search** with a title and platform. Plugin results can be grabbed through the ROM Hub client and then go through normal import and verification.

A metadata-only plugin does not become a game search source. Other capabilities, including assets and cores, belong to ROM Hub and may require its CLI; installing them does not automatically configure an emulator or frontend. For a plugin marked **key needed**, follow that plugin's repository instructions for credentials/configuration.

### Archive.org login

On the installed Archive.org card, enter your email and password to save a login. Both fields are required when replacing it. Login does not grant access to files restricted by their owners.

For headless installations, set `ROM_HUB_ARCHIVE_ORG_EMAIL_FILE` and `ROM_HUB_ARCHIVE_ORG_PASSWORD_FILE` to files readable by ROMarr. Alternatively, use `ROM_HUB_ARCHIVE_ORG_EMAIL` and `ROM_HUB_ARCHIVE_ORG_PASSWORD`. File settings take precedence for each field; an incomplete external login is an error and does not fall back to saved credentials. The legacy `ROMARR_ARCHIVE_ORG_*` names are also supported, but do not mix the two families.

Credentials are stored by ROM Hub, not in ROMarr's settings or plugin configuration. Plugins run with the ROMarr service account's filesystem access, so only install plugins you trust. On headless Linux, the default store keeps its encryption key beside the encrypted file; use an externally supplied `ROM_HUB_SECRET_KEY` or an OS keyring if filesystem readers are in your threat model. Do not put passwords in the Nix store.

### Archive.org and platforms it cannot emulate

Archive.org files games under the emulator that plays them in the browser, so it has no such label for the Xbox 360, Wii, PS3, Switch and similar platforms. An Archive.org plugin that searches those platforms by title (one that sends `requested_platform` with its results) lets ROMarr work out what each item is for from its title, tags and description. The version ROMarr installs by default does not do this yet. Items are sorted into:

- **Confirmed for your platform:** used by both automatic searches and Interactive Search.
- **For another platform:** refused, such as the PC copy of an Xbox 360 game.
- **Unclear:** shown in Interactive Search with the reason, and never grabbed automatically. This covers items that do not say what they are for, titles with unexplained extra words, development builds, demos and press material.

When an automatic search finds only unclear items, its error says how many there are to choose from. An item that turns out to be unusable, such as a disc image split into parts, is blocklisted and the next result is tried.

### Browser-assisted sources

For The ROM Depot, open **Hub → Plugins**, open **The ROM Depot**, and search
under **Try it**. Choose **Open in browser** on a result using the same browser
where you signed in to the source. Your browser handles the download. These
results are available from the plugin dashboard and are excluded from
Interactive Search and automatic grabs.

### Network access for a self-hosted source

If a plugin declares `network_from_env`, set `ROM_HUB_NETWORK_<SLUG>` on the
ROMarr process and restart it. Replace hyphens in the plugin slug with
underscores and use uppercase. For example, a plugin named `test-shop` can
use `ROM_HUB_NETWORK_TEST_SHOP=http://192.168.1.12:8080` to authorize that exact
private HTTP origin. Then enter the shop URL in the plugin's settings.
In Docker Compose, pass the variable into the ROMarr service environment.
For a source that uses HTTPS, grant the hostname. See
[ROM Hub's network grant rules](https://github.com/BlizzHacker/rom-hub/blob/master/CONTRIBUTING.md#operator-run-servers).


## Tested with this release

On **2026-12-21** every official catalogue plugin was installed and run through ROMarr's own plugin calls, inside a ROMarr Docker image built from this release's source with ROM Hub 0.1.0rc1 (rom-hub 4846b5a, the version this release ships), with a scratch config. Earlier runs on the 150a383 image checked each plugin's previous pin and its latest tagged release.

- **Install and health:** all 40 plugins install from the tags this release's catalogue pins and report healthy. Every plugin runs inside the ROM Hub seccomp sandbox.
- **Search:** archive-org, aminet, game-manuals, gamebanana, github-games, homebrew, if-archive, libretro-content, moddb, modrinth, nexusmods, scummvm-freeware, strategywiki, thunderstore and youtube-tutorials return real results. itch-io and universal-db answer from their smaller catalogues: free itch.io games only, and the Universal-DB homebrew list.
- **Metadata, cores, firmware and assets:** discover-discords, gamesgames, libretro-database, libretro-thumbnails and recomplauncher fill metadata for real games. emulators, igir, compressatorium, exo2romm and libretro-cores list cores; open-bios lists firmware; libretro-overlays and retroarch-autoconfig list assets.
- **Refuses with its reason, by design:** archive-org, hasheous and itch-io need an identifier or hash in the game record. libretro-cheats asks you to narrow it to a system. ludusavi covers PC games only.
- **Blocked by the site:** GameFAQs answered searches in two runs, then started refusing the test machine with HTTP 403. The plugin says so and suggests configuring FlareSolverr.
- **Needs an account key:** CurseForge needs a free CurseForge Core API key (or the host's FlareSolverr), because curseforge.com refuses automated requests. Demozoo needs a Demozoo API key, and RetroAchievements needs a web API key.
- **Nexus Mods searches one game at a time.** Put the game's Nexus domain in front of the query (`skyrimspecialedition:SkyUI`), or set the plugin's `game_domain`. The default is Diablo II: Resurrected.
- **Fixed in this release:** game-communities 1.0.0 crashed on every metadata lookup. The catalogue now pins 1.1.0, which works. game-trailers 1.0.0 has the same crash; its fixed release is waiting on a correctly numbered plugin tag.

The download clients added in this release (JDownloader 2, pyLoad-ng and Gopeed) were tested against real instances, driven by ROMarr's own client code at commit 150a383; that code is unchanged in this release. See each client's page under [clients](clients/).

## Examples in the catalogue

These entries and their tagged source repositories were checked on **2026-10-24**. They are also present in the catalogue pinned by ROMarr's Docker build. This confirms that the plugins are available to install; each upstream service can still be unavailable, change its API, or restrict individual files.

| Plugin | Purpose | Source |
|---|---|---|
| **Homebrew Hub** | Search/import GB/GBC homebrew from gbdev's catalogue | [rom-hub-homebrew v0.3.0](https://git.romarr.app/romarr/rom-hub-homebrew/tree/v0.3.0) |
| **ScummVM freeware games** | Search/import the supported freeware collection | [rom-hub-scummvm-freeware v0.2.0](https://git.romarr.app/romarr/rom-hub-scummvm-freeware/tree/v0.2.0) |
| **Aminet** | Search/import from the Amiga archive | [rom-hub-aminet v0.2.0](https://git.romarr.app/romarr/rom-hub-aminet/tree/v0.2.0) |
| **libretro Thumbnails** | Metadata/artwork capability, rather than game search | [rom-hub-libretro-thumbnails v0.2.0](https://git.romarr.app/romarr/rom-hub-libretro-thumbnails/tree/v0.2.0) |
| **Igir 1G1R Collection Manager** | Igir v5.8.0 1G1R DAT verification, patching (BPS/IPS/UPS/Xdelta3/PMSR) & cleanup for RomM, Gaseous, Retrom, ES-DE & Batocera | [rom-hub-igir v0.1.0](https://git.romarr.app/romarr/rom-hub-igir/tree/v0.1.0) |
| **eXo2romm** | Repackage eXoDOS game zips for standalone RomM playback by rewriting pack-root `dosbox.conf` mounts (credits [derkommutator/eXo2romm](https://github.com/derkommutator/eXo2romm); inspired to assist more users) | [rom-hub-exo2romm v0.1.0](https://git.romarr.app/romarr/rom-hub-exo2romm/tree/v0.1.0) |

eXo2romm only reads and writes inside your configured library folders, download folders, ROMarr data folder and the default eXoDOS paths (`/data/eXoDOS`, `/var/lib/romm/library`). Download-client staging folders count as download folders. To use another folder, add it to the `EXO2ROMM_ROOTS` environment variable of the ROMarr service or container (separate entries with `:` on Linux, `;` on Windows). It is deliberately not a web setting, so an API client cannot widen its own access.

The [full catalogue](https://github.com/BlizzHacker/rom-hub/blob/master/catalog/plugins.json) also includes Archive.org, Demozoo, IF Archive and the expanded **Guides, Tutorials, Open-Source Games/Bots, and Mod Communities** plugins below.

### Expanded Ecosystem: Guides, Tutorials, Open-Source Repos, Mods & Bots

All 11 plugins below implement `search`, `importer`, and `stream` (direct browser view); 10 download full files/releases, while `youtube-tutorials` plans metadata, a thumbnail, and optional captions (streaming the video in-browser without downloading the video file):

| Plugin | Category | What it covers | Key / Solver |
|---|---|---|---|
| **GameFAQs** (`gamefaqs`) | Guides & FAQs | Walkthroughs, FAQs, and maps (`?single=1&print=1` HTML/TXT) | Optional FlareSolverr |
| **StrategyWiki** (`strategywiki`) | Guides & FAQs | Open MediaWiki walkthroughs, chapters, and plain-text guides | None |
| **Game Manuals** (`game-manuals`) | Manuals & Guides | Scanned PDF/CBZ/EPUB player's guides & manuals on Archive.org | None |
| **YouTube Tutorials** (`youtube-tutorials`) | Video Tutorials | Keyless tutorial/walkthrough search, metadata, thumbnails & captions (optional YouTube Data API v3 key) | Optional `api_key` |
| **GitHub Games & Bots** (`github-games`) | Repos & Bots | Open-source games, source ports, game bots (Diablo II, WoW, Minecraft, OSRS), and mod tools (`releases/latest` + source zip) | Optional `github_token` |
| **CurseForge** (`curseforge`) | Mods & Addons | WoW, Minecraft, Stardew Valley, BG3, and more (`api.curseforge.com/v1` + ForgeCDN formula + web fallback) | Optional `api_key` / FlareSolverr |
| **ModDB** (`moddb`) | Mods & Conversions | Classic & modern PC game mods (Diablo II LoD, S.T.A.L.K.E.R., Doom) with 2-step mirror resolution | Optional FlareSolverr |
| **Nexus Mods** (`nexusmods`) | Mods | Anonymous GraphQL v2 search across all Nexus games + v1 file downloads for Premium keys (or browser stream for free) | Optional `api_key` |
| **Modrinth** (`modrinth`) | Mods & Modpacks | Minecraft mods, modpacks, plugins & shaders via open API v2 & direct CDN | None |
| **Thunderstore** (`thunderstore`) | Mods | 100+ modded games (Valheim, Lethal Company, Risk of Rain 2, etc.) | None |
| **GameBanana** (`gamebanana`) | Mods & Tools | Mods, skins, maps, and modding tools via API v11 | None |

### Optional FlareSolverr for Cloudflare-protected Hub sources

For upstream websites that return Cloudflare challenges to plain HTTP requests (such as `gamefaqs.gamespot.com`, `www.moddb.com`, or unauthenticated `www.curseforge.com` web search), enter your **FlareSolverr URL** (for example `http://localhost:8191`) under **Settings → General**, or set `ROM_HUB_FLARESOLVERR_URL`. ROM Hub runs FlareSolverr strictly host-side inside the broker/downloader transport — untrusted plugin subprocesses never receive the solver URL or clearance cookies.

### gamesgamesgamesgamesgames Video Game Standard (`rom-hub-gamesgames`)

The `gamesgames` ROM Hub plugin ([`BlizzHacker/rom-hub-gamesgames`](https://git.romarr.app/romarr/rom-hub-gamesgames)) packages [gamesgamesgamesgamesgames](https://github.com/gamesgamesgamesgamesgames)' decentralized video game data architecture as an opt-in metadata plugin (`[capabilities] metadata`) rather than baking ATProto into ROMarr core:

- **Video Game Lexicons ([gamesgamesgamesgamesgames/lexicon](https://github.com/gamesgamesgamesgamesgames/lexicon))**:
  - `games.gamesgamesgamesgames.game`: Unified open standard for video games with IGDB, Wikidata, and ROMarr/RomM links.
  - `games.gamesgamesgamesgames.release`: Platform editions, dump formats, and cryptographic DAT verification checksums (SHA-256, CRC32, MD5).
  - `games.gamesgamesgamesgames.playState`: Decentralized player progression (`playing`, `completed`, `backlog`, `dropped`, `wishlist`), play time, and ratings synced across your screens.
  - `games.gamesgamesgamesgames.achievement`: Cross-game trophies and achievements recorded on your personal game shelf.
  - `dev.cartridge.verificationRequest`: Verification requests stored in your DID that carry a SHA-256 or CRC32 checksum for a No-Intro or Redump candidate. The plugin does not compare the checksum with DAT data or sign the request.
- **Embedded Gaming AppView ([gamesgamesgamesgamesgames/happyview](https://github.com/gamesgamesgamesgamesgames/happyview))**:
  - In `v0.1.0`, the plugin manifest registers a metadata provider (`enrich`); standalone HTTP XRPC endpoints (`games.gamesgamesgamesgames.getGame`, `listGames`, `getPlayState`) and background Jetstream event indexing are helper classes inside `gamesgames.lexicons` and are not exposed as host HTTP routes unless wired separately.
- **Sovereign Gaming Studio ([gamesgamesgamesgamesgames/cartridge](https://github.com/gamesgamesgamesgamesgames/cartridge))**:
  - Portable, player-owned game libraries and shelf records that travel with your gaming handle across devices.

## Add ROM Hub to a source or LXC installation

Install Git using your operating system's package manager. Then install the host into **ROMarr's own virtual environment**. This example uses the same pinned Hub revision as the Docker image:

```bash
# Proxmox installation path; change it for your own source checkout.
/opt/romarr/.venv/bin/python -m pip install \
  "rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/da5a1811bac2e477e87bdb026f311d3ff9cf834f.tar.gz"
```

**Upgrading an existing install:** every Hub revision reports version 0.1.0, so pip says
`Requirement already satisfied` and keeps the old files. Force it, for `rom-hub` only, then
restart ROMarr so it loads the new module:

```bash
/opt/romarr/.venv/bin/python -m pip install --force-reinstall --no-deps \
  "rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/da5a1811bac2e477e87bdb026f311d3ff9cf834f.tar.gz"
```

For a checkout using `.venv`, use `.venv/bin/python` instead. Installing into system Python or another virtual environment will not make the package available to ROMarr. Refresh the Plugins page after installing; restart ROMarr after a package upgrade if it has already loaded an older module.

For the advanced [Windows source helper](INSTALL.md#windows-source-install), run from the repository directory:

```powershell
.\.venv-windows\Scripts\python.exe -m pip install "rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/da5a1811bac2e477e87bdb026f311d3ff9cf834f.tar.gz"
```

To upgrade an existing Windows install, add `--force-reinstall --no-deps`, then restart ROMarr:

```powershell
.\.venv-windows\Scripts\python.exe -m pip install --force-reinstall --no-deps "rom-hub @ https://github.com/BlizzHacker/rom-hub/archive/da5a1811bac2e477e87bdb026f311d3ff9cf834f.tar.gz"
```

Use your chosen virtual-environment path if you changed `-VenvDirectory`. Git must be on `PATH` when installing plugin repositories. The Hub page reports the lack of Linux sandbox support on Windows; do not assume it is confined there.

### Plugin execution policy

Linux needs a working `pyseccomp` filter for plugin execution by default.
If the Plugins page reports confinement unavailable, install the missing
runtime dependency or use a Linux host with seccomp support. ROMarr itself
continues to run when plugin execution is refused.

On a Linux host whose kernel lacks usable seccomp, an operator can explicitly
set `ROMARR_ALLOW_UNSANDBOXED_PLUGINS=1` in ROMarr's service/container
environment and restart. This runs plugins **with no confinement**; it is not a
filesystem allowlist. Windows and macOS have no seccomp at all, so the desktop
apps run plugins unconfined and the Hub page says so; install only plugins you
trust there. An old
`ROM_HUB_ALLOW_UNSANDBOXED=1` setting alone no longer enables fallback.

Search and fetch do not need library passwords: ROMarr files the results.
Legacy Hub CLI workflows that need the library login can explicitly enable
`ROMARR_PLUGIN_BACKEND_CREDENTIALS=1`. This grants the trusted Hub CLI the
configured backend username/password and preserves URL credentials; it never
grants ROMarr's API key or download-client secrets. Separate credentials
configured deliberately on a plugin remain that plugin's responsibility.

The worker bootstrap uses isolated Python startup and loads the SDK and
seccomp binding before allowing imports from the plugin directory. Existing
plugins use the same manifest, configuration and protocol. Python startup
hooks and shadow SDK packages inside a plugin are not supported extension
points. The sandbox still allows ordinary filesystem reads as ROMarr's user;
install only authors you trust. See [SECURITY.md](../SECURITY.md#plugins--read-this-before-installing-one).

Installed plugin state lives under `ROM_HUB_HOME`. Docker sets this to `/config/rom-hub`, so it survives container recreation when `/config` is mounted. Source installs should set it to a writable persistent directory before starting ROMarr.

## Troubleshooting

| Message or symptom | What to check |
|---|---|
| **ROM Hub is not installed** | Architecture and Python environment in the availability table |
| Plugin installation fails | Git is installed; the repository/ref exists; the host can reach it; Hub's home is writable |
| **Plugins are installed but not part of search yet** | Add, test and save a **ROM Hub** download client |
| A plugin never appears in search | It is enabled and declares `search`; check its supported platforms and source-specific requirements |
| Source returns no files or an access error | Read the plugin's output and upstream access rules; another source may be needed |

Plugin authors can use ROM Hub's [contribution guide](https://github.com/BlizzHacker/rom-hub/blob/master/CONTRIBUTING.md). ROMarr's Plugins page also supports checking a repository URL and submitting a plugin for the shared catalogue.

## Supportive Library Shell, Device Fleet Sync, Igir v5.8.1 & Open-Eyes MCP

ROMarr's **Hub → Library Shell** (`/#portal`), **Hub → Plugins** (`/#hub`), and **System → Ecosystem** (`/#ecosystem`) views empower your existing stack without replacing it:

- **Supportive Library Shell (Iframe Portal)**: Embed **RomM**, **Retrom**, **Gaseous**, **Gameyfin**, or **GG Requestz** directly inside ROMarr with one-click API rescans, Igir v5.8.1 1G1R verification, Netplay SHA-1 hash seeding, and reverse-proxy CSP header guidance.
- **Multi-Device & Network Fleet Manager (`/api/v1/hub/fleet`)**: Synchronize verified 1G1R sets and `gamelist.xml` / Playnite / LaunchBox manifests across local LAN/SMB/NFS shares, SSH/Tailscale handhelds, and cloud WebDAV targets — supporting **ES-DE**, **Raspberry Pi / RetroPie / ArcadePunks / Batocera**, **Argosy Launcher**, **Grout** (muOS/NextUI), **DeckRommSync** (Steam Deck), **SwitchRomM / Tinfoil**, **pkgj / pkgi / fpkgi**, **Kekatsu**, and **RetroArch Cloud Sync**.
- **Igir v5.8.1 1G1R Front-End (`/api/v1/hub/igir`)**: Full GUI and API wrapper for Igir v5.8.1 with native `{romm}`, `{es}`, and `{batocera}` output folder tokens. Both ROMarr Docker images include Igir. Point the form at paths inside the container, such as the mounted ROM and DAT directories. Set the ROMarr process environment variable with a positive number of seconds (for example, `ROMARR_IGIR_TIMEOUT=7200`) for larger collections. Runs default to 600 seconds. ROMarr keeps Igir's hash cache under ROM Hub's data folder. Set `ROMARR_IGIR_CACHE` to an absolute cache file path or to `off` for a fresh cache per run. Concurrent runs use a temporary cache while the shared cache is busy. Igir is a separately licensed GPL-3.0 tool. Its corresponding source is available from the [bundled Igir version](https://github.com/emmercm/igir/tree/v5.8.1).
- **ROMarr MCP (`/api/v1/mcp`)**: Connect Claude, Codex, Hermes or Antigravity directly to your own server. Streamable HTTP and a portable stdio bridge support API-key authentication. Read-only tools are enabled by default; [setup and permissions](MCP.md). Open-Eyes is a separate optional desktop-control tool.
- **Chat Agent (`/api/v1/chat`)**: A built-in chat panel that uses your own Ollama, OpenAI-compatible or Anthropic model with ROMarr's tools. Off until enabled; actions that change your library wait for your confirmation. [Setup and tools](CHAT-AGENT.md).

### Platform-specific searches

Interactive Search translates ROMarr platform names into the identifiers
ROM Hub sources expect. For example, selecting **Sega Genesis / Mega Drive**
queries the plugins as `genesis`; you do not need to clear the platform filter.
The same translation covers TurboGrafx-16, Odyssey 2, ZX81, and Apple II.
Your saved platform choices and library folders stay the same.


## Submitting a plugin or contacting the maintainer

Plugin submitters can host their plugin on **any** public Git host (GitHub, GitLab, Codeberg, Gitea, Forgejo, `git.romarr.app`, `git.moveweight.com`, or `git.blizzhackers.net`) and submit it via [ROM Hub Plugin Submission](https://github.com/BlizzHacker/rom-hub/issues/new?template=plugin_submission.yml).

If you encounter a private Git repository, need help moving or mirroring a plugin off GitHub, or want to reach the maintainer directly, visit **[romarr.app/#plugin-contact](https://romarr.app/#plugin-contact)**, email **[me@romarr.app](mailto:me@romarr.app)**, or join **[Discord](https://discord.gg/ZVzTpDjNV7)**.

### Attach a game manual

Open a game from **Games**, then expand **Manual**. **Find with Game Manuals**
uses only the installed, enabled Game Manuals plugin. Select a result to save
the linked Archive.org PDF when the plugin offers one, or its browser reader
otherwise. Alternatively paste a public HTTPS link ending in **.pdf**.
External files open in their own tab; ROMarr does not proxy their contents.

For an existing file, place a PDF of at most 32 MiB beside the ROM with the same
basename (for example, **Super Metroid.sfc** and **Super Metroid.pdf**) or with
**-manual.pdf** or **.manual.pdf** appended to the ROM stem. Select **Attach
nearby PDF**. The PDF stays where it is and opens in your browser's PDF viewer
when available. Detaching removes only the reference, not the file.

A nearby PDF can also download under the destination frontend's expected
filename. Put the ES-DE export under
**<game media directory>/<system>/manuals/**, mirroring any ROM subfolders.
Put the RetroBat export under **roms/<system>/manuals/**. These exports are
downloads, not automatic writes into a frontend's media directory. See the
[ES-DE media guide](https://docs.es-de.org/userguide/#manually-copying-game-media-files)
and [RetroBat media guide](https://wiki.retrobat.org/navigation/scraping-and-metadata).
