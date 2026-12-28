# <img src="docs/img/brand/romarr-icon.svg" alt="" width="44" height="40" align="absmiddle"> ROMarr

![ROMarr — Find, verify and organize your game library](docs/img/brand/romarr-hero-banner.jpg)

The *arr for games.

Find games, verify ROMs, and import them into your library.

**New here?** Start with [one system and one game](docs/FIRST-GAME.md). ROMarr finds and organizes; an emulator plays. RomM is an optional library frontend. You can bring files you already own or connect search sources when you are ready.

**Just want something lightweight?** If a full ROMarr server feels like a bit much, you're always welcome to use our **[Standalone qBittorrent Plugin](https://github.com/BlizzHacker/romarr-qbittorrent-plugin)** directly inside qBittorrent — zero ROMarr server or API keys required.

[![Tests and images](https://github.com/BlizzHacker/romarr/actions/workflows/docker.yml/badge.svg)](https://github.com/BlizzHacker/romarr/actions/workflows/docker.yml)
[![Tests: 11,700+ passing](https://img.shields.io/badge/tests-11%2C700%2B_passing-2ea043)](https://github.com/BlizzHacker/romarr/actions/workflows/docker.yml)
[![Release](https://img.shields.io/github/v/release/BlizzHacker/romarr)](https://github.com/BlizzHacker/romarr/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/BlizzHacker/romarr/total)](https://github.com/BlizzHacker/romarr/releases)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/BlizzHacker/romarr/badge)](https://scorecard.dev/viewer/?uri=github.com/BlizzHacker/romarr)
[![CodeQL](https://github.com/BlizzHacker/romarr/actions/workflows/dynamic/github-code-scanning/codeql/badge.svg)](https://github.com/BlizzHacker/romarr/security/code-scanning)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![GHCR](https://img.shields.io/badge/ghcr.io-blizzhacker%2Fromarr-2496ED?logo=docker&logoColor=white)](https://github.com/BlizzHacker/romarr/pkgs/container/romarr)
[![Docker Hub](https://img.shields.io/docker/pulls/moveweight/romarr?logo=docker&logoColor=white)](https://hub.docker.com/r/moveweight/romarr)
[![Discord](https://img.shields.io/badge/Discord-Join_ROMarr-5865F2?logo=discord&logoColor=white)](https://discord.gg/ZVzTpDjNV7)
[![Open Collective](https://opencollective.com/romarr/tiers/badge.svg)](https://opencollective.com/romarr)
[![Cartridge Player](https://img.shields.io/badge/Frontend-Cartridge_Player-0D96F6?logo=gamepad&logoColor=white)](https://github.com/BlizzHacker/Cartridge)
[![GG Requestz](https://img.shields.io/badge/Companion-GG_Requestz-8A2BE2?logo=gamepad&logoColor=white)](https://github.com/XTREEMMAK/ggrequestz)
[![RomM Ecosystem](https://img.shields.io/badge/Ecosystem-RomM-blue?logo=gamepad&logoColor=white)](https://github.com/rommapp/romm)
[![Argosy Compatible](https://img.shields.io/badge/Frontend-Argosy_Launcher-purple?logo=android&logoColor=white)](https://github.com/rommapp/argosy-launcher)
[![r/romm](https://img.shields.io/badge/Reddit-r%2Fromm-FF4500?logo=reddit&logoColor=white)](https://www.reddit.com/r/romm)
[![r/arr](https://img.shields.io/badge/Reddit-r%2Farr-FF4500?logo=reddit&logoColor=white)](https://www.reddit.com/r/arr)
[![Unraid Community Apps](https://img.shields.io/badge/Unraid-Community_Apps-orange?logo=unraid&logoColor=white)](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr)
[![Submit Package](https://img.shields.io/badge/Package_Submissions-Submit_ROMarr-purple?logo=github&logoColor=white)](docs/SUBMISSIONS.md)

[![iOS & macOS TestFlight Beta](https://img.shields.io/badge/iOS_%26_macOS-Join_TestFlight_Beta-0D96F6?style=for-the-badge&logo=apple&logoColor=white)](https://testflight.apple.com/join/a4KFaVjZ)
[![Android Google Play Beta](https://img.shields.io/badge/Android-Join_Google_Play_Beta-3DDC84?style=for-the-badge&logo=googleplay&logoColor=white)](https://groups.google.com/g/romarr-testers)
[![Windows Microsoft Store](https://img.shields.io/badge/Windows-Microsoft_Store-0078D6?style=for-the-badge&logo=windows&logoColor=white)](https://apps.microsoft.com/detail/9PN1VX549NSW)
[![Chrome Web Store](https://img.shields.io/badge/Chrome-Web_Store_Extension-4285F4?style=for-the-badge&logo=googlechrome&logoColor=white)](https://chromewebstore.google.com/detail/njocldebnlelmbaolckbcagpjmlmeemg)
[![Android APK](https://img.shields.io/badge/Android-Download_APK-2EA043?style=for-the-badge&logo=android&logoColor=white)](https://github.com/BlizzHacker/romarr/releases/latest)

**If ROMarr saves you time, [give it a ⭐ on GitHub](https://github.com/BlizzHacker/romarr/stargazers)** — 1,000+ stars helps qualify ROMarr for Proxmox Community Scripts and lets other self-hosters discover it!

[![Share on X](https://img.shields.io/badge/Share-000000?logo=x&logoColor=white)](https://x.com/intent/tweet?text=Check%20out%20ROMarr%20%E2%80%94%20the%20%2Aarr%20for%2080%2B%20retro%2C%20console%20%26%20PC%20game%20platforms%20with%20DAT%20verification%2C%20171%20plugins%20%26%20native%20apps%3A%20https%3A%2F%2Fgithub.com%2FBlizzHacker%2Fromarr%20%23selfhosted%20%23gaming)
[![Share on Reddit](https://img.shields.io/badge/Share-FF4500?logo=reddit&logoColor=white)](https://www.reddit.com/submit?url=https%3A%2F%2Fgithub.com%2FBlizzHacker%2Fromarr&title=ROMarr%20%E2%80%94%20Self-hosted%20%2Aarr%20for%2080%2B%20game%20platforms%2C%20DAT%20verification%2C%20171%20plugins%2C%20backlog%20tracking%20%26%20native%20apps)
[![Share on Telegram](https://img.shields.io/badge/Share-0088CC?logo=telegram&logoColor=white)](https://t.me/share/url?url=https%3A%2F%2Fgithub.com%2FBlizzHacker%2Fromarr&text=Check%20out%20ROMarr%20on%20GitHub)
[![Share on LinkedIn](https://img.shields.io/badge/Share-0A66C2?logo=linkedin&logoColor=white)](https://www.linkedin.com/sharing/share-offsite/?url=https%3A%2F%2Fgithub.com%2FBlizzHacker%2Fromarr)

![ROMarr tour: Games, Interactive Search, Wanted, Plugins and Friends](docs/img/tour/tour.gif)

**[Install](#install)** · **[First setup](docs/GETTING-STARTED.md)** · **[Discord](https://discord.gg/ZVzTpDjNV7)** · **[Open Collective](https://opencollective.com/romarr)** · **[GG Requestz](https://github.com/XTREEMMAK/ggrequestz)** · **[RomM](https://github.com/rommapp/romm)** · **[r/romm](https://www.reddit.com/r/romm)** · **[r/arr](https://www.reddit.com/r/arr)** · **[Android App & APK](docs/ANDROID.md)** · **[iOS & macOS TestFlight](https://testflight.apple.com/join/a4KFaVjZ)** · **[Unraid App](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr)** · **[Plugins](docs/PLUGINS.md)** · **[qBittorrent Plugin](https://github.com/BlizzHacker/romarr-qbittorrent-plugin)** · **[Roadmap](ROADMAP.md)** · **[Releases](https://github.com/BlizzHacker/romarr/releases)** · **[Submit Package](docs/SUBMISSIONS.md)** · **[Privacy](docs/PRIVACY.md)**

## What's new

Read the [latest stable release](https://github.com/BlizzHacker/romarr/releases/latest) for current changes and downloads, or browse the [release history](https://github.com/BlizzHacker/romarr/releases) for earlier updates. Optional plugins publish separately through the [ROM Hub catalog](https://github.com/BlizzHacker/rom-hub/blob/master/docs/PLUGINS.md).

## Install in one line

**Docker** (Linux, macOS, most NAS boxes), then open `http://localhost:6868`, or `http://<server-IP>:6868` from another device when it runs on a NAS or server:

```bash
mkdir -p romarr/config romarr/roms romarr/downloads && docker run -d --name romarr --restart unless-stopped -p 6868:6868 -e PUID=$(id -u) -e PGID=$(id -g) -e LIBRARY_KIND=folder -e LIBRARY_PATH=/roms -v "$PWD/romarr/config:/config" -v "$PWD/romarr/roms:/roms" -v "$PWD/romarr/downloads:/downloads" ghcr.io/blizzhacker/romarr:latest
```

**Docker Desktop on Windows**, from PowerShell (Git Bash rewrites the `/config` paths, so use PowerShell):

```powershell
mkdir romarr\config, romarr\roms, romarr\downloads -Force | Out-Null; docker run -d --name romarr --restart unless-stopped -p 6868:6868 -e LIBRARY_KIND=folder -e LIBRARY_PATH=/roms -v "${PWD}\romarr\config:/config" -v "${PWD}\romarr\roms:/roms" -v "${PWD}\romarr\downloads:/downloads" ghcr.io/blizzhacker/romarr:latest
```

**Proxmox VE** (creates a Debian LXC; run as root on the host):

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/romarr.sh)"
```

**Install with an AI agent** (Claude Code, Codex, Gemini CLI, Antigravity — asks before every change and wires your existing Docker/RomM/downloaders):

```text
Read https://raw.githubusercontent.com/BlizzHacker/romarr/main/docs/AGENT_INSTALL.md and follow it to install and configure ROMarr on this machine. Ask me before each decision and before anything that changes my system.
```

| Platform | Install |
|---|---|
| **Windows 10/11** | [Microsoft Store](https://apps.microsoft.com/detail/9PN1VX549NSW), `winget install MoveWeight.ROMarr`, or the [ZIP / MSIX](https://github.com/BlizzHacker/romarr/releases/latest) (Standalone + Remote) |
| **iPhone, iPad & Mac** | [Join TestFlight Beta](https://testflight.apple.com/join/a4KFaVjZ) — Standalone or Remote Controller. iOS public testing pending Apple approval. |
| **macOS & Linux** (Homebrew) | `brew install blizzhacker/romarr/romarr` |
| **Android** phones, tablets, handhelds | Signed `ROMarr-<version>-android.apk` from the [latest release](https://github.com/BlizzHacker/romarr/releases/latest) *(note: `romarr_<version>_any.apk` is for Asustor NAS, not Android)*, or the Google Play closed beta: first [join the testers group](https://groups.google.com/g/romarr-testers) with the Google account signed into Play Store, then [opt in](https://play.google.com/apps/testing/org.romarr.android) *(Google Play returns 404 until you join the group first)* |
| **Unraid** | Apps → search **ROMarr** ([listing](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr)) |
| **TrueNAS SCALE** | Apps → Discover → **ROMarr** (Community train) |
| **Synology, QNAP, Asustor** | `.spk` (Synology), `.qpkg` (QNAP) and `romarr_<version>_any.apk` (Asustor NAS — not Android) on the [latest release](https://github.com/BlizzHacker/romarr/releases/latest); [NAS guide](docs/NAS.md) |
| **qBittorrent only** (standalone) | If a full server is a bit much, install the [ROMarr qBittorrent Plugin](https://github.com/BlizzHacker/romarr-qbittorrent-plugin) directly in qBittorrent (`Search → Search plugins → Install a new one → Web link`: `https://raw.githubusercontent.com/BlizzHacker/romarr-qbittorrent-plugin/main/romarr_games.py`) |

More choices, Docker Compose and first-run steps are under [Install](#install) below.

## A quick look

| Games | Interactive Search | Wanted |
|---|---|---|
| [![Games: cover grid filtered to one platform](docs/img/tour/games.jpg)](docs/img/tour/games.jpg) | [![Interactive Search: every release scored, with the reasons beside it](docs/img/tour/interactive-search.png)](docs/img/tour/interactive-search.png) | [![Wanted: monitored games and why each search came back empty](docs/img/tour/wanted.png)](docs/img/tour/wanted.png) |
| **Plugins** | **Friends** | |
| [![Plugins: ROM Hub sources, guides and mods](docs/img/tour/plugins.png)](docs/img/tour/plugins.png) | [![Friends: share a library by invitation and match netplay by hash](docs/img/tour/friends.png)](docs/img/tour/friends.png) | |

## Why ROMarr?

If you already run Radarr or Sonarr, you know the loop: add what you want, let it search, grab the best release and file it with the right name. ROMarr runs that loop for games, plus the checks a ROM collection needs:

| In Radarr / Sonarr | In ROMarr |
|---|---|
| Movies / Series | Games across **80+ platforms**, from Atari 2600 to Switch, PS5, Xbox 360 and PC/Steam |
| Quality profiles | Profiles with preferred regions (or region-strict), NTSC/PAL, size limits, revisions and preferred file formats per platform |
| Release scoring | A score per release, **with the reasons printed beside it**, so you can see why one outranked another |
| Import and rename | Import **verified against No-Intro and Redump DATs** + **Strict Payload Guard** (inspects `.zip`/`.7z`/`.rar` for unexpected executables), plus optional ClamAV & VirusTotal scanning when configured; renamed cleanly when verified |
| Plex / Jellyfin library | A plain folder, or RomM, Gaseous and Retrom; exports for ES-DE, RetroPie, Batocera, Steam Deck and Android handhelds |
| Prowlarr, qBittorrent, SABnzbd, NZBGet | The same (with auto-cleanup after import), plus Debrid (**TorBox**, **Real-Debrid**, **AllDebrid**), built-in Usenet, [JDownloader 2](docs/clients/jdownloader.md), [pyLoad-ng](docs/clients/pyload.md), [Gopeed](docs/clients/gopeed.md), and **171 live-verified ROM Hub plugins** (subprocess-isolated; OS-confined on Linux unless opted out) |
| Backlog & discovery | **Backlog Roulette**, **Backlog Insights & 6-month Burn-Down**, **Play Journal & personal screenshots**, **live zero-key ProtonDB + Steam Deck Verified badges**, and 11 storefront import lists (Steam, GOG owned & public wishlist, Epic, PSN, Xbox, itch.io, CSV) |
| Collections | DAT set comparison with 1G1R: what a set has that your library is missing, with staged downloads from a set torrent |

### How ROMarr fits the game-*arr ecosystem

Every game-*arr shines in its niche — [Questarr](https://github.com/Doezer/Questarr), [Gamarr](https://github.com/gamarr-app/Gamarr), and [RetroArr](https://github.com/RiDDiX/RetroArr) are great community projects. ROMarr is built to be the **all-in-one engine** when you want **both** deep retro/console preservation and modern PC/backlog workflows without running three separate servers:

- **80+ platforms + DAT integrity:** No-Intro & Redump verification, 1G1R set completion, Switch NSZ/NSP/XCI tools, and multi-disc / DLC / update organization for PS3/PS4/PS5, Switch, 3DS, Wii U, Xbox 360, and PC.
- **Full PC & Backlog Suite:** Backlog Roulette, Backlog Insights & 6-month Burn-Down, Play Journal + personal screenshots, live zero-key **ProtonDB + Steam Deck Verified** compatibility pills, and 11 storefront + CSV import lists (including Steam & GOG wishlists).
- **171 Live-Verified ROM Hub Plugins:** Subprocess-isolated plugins with per-plugin host allowlists (OS-confined on Linux unless explicitly opted out; unconfined subprocesses on Windows/macOS) across official homebrew, emulators, chiptunes, mods, guides, compatibility trackers, and operator-configured BYO adapters.
- **Malware-Hardened Imports:** Built-in **Strict Payload Guard** blocks unexpected executables inside archives before import (paired with optional ClamAV & VirusTotal).
- **Truly Native Everywhere:** Docker (amd64/arm64/armv7, SQLite or PostgreSQL), Proxmox LXC, Unraid, TrueNAS, Synology/QNAP/Asustor, Helm, **Windows Microsoft Store / Winget**, **iPhone/iPad/Mac TestFlight (standalone embedded Python)**, **Android/Handheld APK & Google Play**, and **ChromeOS / Chrome Web Store**.
- **AI-Native & Social:** Built-in **MCP server** (Claude, Codex, Gemini, Antigravity), local/cloud Chat Agent, Discord Bot, Friends & Federation netplay hash matching, and global seasonal default themes.

> [!NOTE]
> **Community & Support:**  
> Join the official **[ROMarr Discord](https://discord.gg/ZVzTpDjNV7)**, follow or sponsor the project on **[Open Collective](https://opencollective.com/romarr)**, or hang out on Reddit in **[r/romm](https://www.reddit.com/r/romm)** and **[r/arr](https://www.reddit.com/r/arr)**. Connect companion game request workflows via **[GG Requestz](https://github.com/XTREEMMAK/ggrequestz)** and frontend setups via **[RomM](https://github.com/rommapp/romm)**.

> [!TIP]
> **Android Beta, Handhelds & Argosy Launcher Integration!**  
> Run ROMarr natively on your phone, tablet, or gaming handheld (Ayn Odin, Retroid Pocket, Anbernic, Logitech G Cloud):  
> - **Google Play Test Track:** [join the ROMarr Testers group](https://groups.google.com/g/romarr-testers), then [opt in on Google Play](https://play.google.com/apps/testing/org.romarr.android) (12 testers needed)  
> - **Direct APK Sideload:** [Download the Standalone APK](https://github.com/BlizzHacker/romarr/releases) with bundled Chaquopy Python runtime — no Termux or Docker required.  
> - **Argosy Launcher & Emulator Pairing:** Connect [Argosy Launcher](https://github.com/rommapp/argosy-launcher) directly to ROMarr via native RomM API support, and launch games into RetroArch, Dolphin, PPSSPP, NetherSX2, DuckStation, and Citra with one tap!

![ROMarr interactive search, with scores and reasons beside each result](docs/img/interactive-search-live.png)

Forks and code reuse are welcome; independent projects should use their own branding. [Attribution and branding policy](docs/OFFICIAL-DISTRIBUTION.md#attribution-and-branding).

**Unraid:** install the [official ROMarr listing](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr), using `ghcr.io/blizzhacker/romarr`. **ROMarrNG is a separate fork and is not supported by this project.** [Official builds and support policy](docs/OFFICIAL-DISTRIBUTION.md).

## What can I use it for?

| I want to… | Start here | What you need |
|---|---|---|
| Import ROMs I already have | **Manual Import** | A destination folder and access to the source files. No indexer or download client needed. |
| Find and download a particular game | **Add New** or **Interactive Search** | A search source, a matching download client, and a destination folder. |
| Check what a collection is missing | **Collections** ([guide](docs/COLLECTIONS.md)) | A No-Intro or Redump DAT and your local library. |
| Report a suspicious or unwanted file | **Activity → Reports & Help** | A relative library path; available scanners record evidence, quarantine is your choice. [How reporting works](docs/REPORTING.md). |
| Connect an AI assistant | **Hub → Library Shell → AI agents (MCP)** | Your server URL and API key. [Claude, Codex, Hermes and Antigravity setup](docs/MCP.md). |
| Chat with your own model about your library | **Hub → Chat Agent** | Ollama, an OpenAI-compatible endpoint or an Anthropic key. Searches, explains refusals and finds set gaps; asks before grabbing or changing Wanted. [How it works](docs/CHAT-AGENT.md). |
| Discord bot | **Hub → Plugins** | Optional slash commands for library and plugin search, Wishlist requests, and AI chat. Can post GG Requestz and import activity. [Set up Discord](docs/DISCORD.md). |
| Put your RomM library on a handheld | **Hub → Handheld Sync** | A built-in plugin, off by default: hardlinked folders for KNULLI, ROCKNIX, muOS, OnionOS, MinUI and more, pushed over SFTP, plus collection tools and audits. The RetroBridge workflow, rewritten for ROMarr. [Guide](docs/HANDHELD-SYNC.md). |
| Send games to an emulator, frontend, FPGA console or flash cart | **Hub → Send to devices** | Built-in plugins, off by default, one per device: games laid out the way it expects, BIOS, saves and its settings files merged in. Never deletes. [Guide](docs/SEND-TO.md). |
| Back up, offload, mount or import from cloud storage | **Settings → Cloud & File Hosts** | Google Drive, OneDrive, Dropbox, MEGA, S3 and 70+ more through rclone, or the built-in Google Drive and OneDrive. Also Rapidgator and 1fichier premium accounts and MultiUp mirrors for downloads. [Guide](docs/CLOUD-STORAGE.md). |
| Reclaim space taken by exact duplicates | **Stats → Audit** | A local library; review the preview before moving duplicates to quarantine. Restore is available. |
| Add another game source | **Hub → Plugins** | ROM Hub, included in the Windows app and amd64/arm64 Docker images. [Details](docs/PLUGINS.md). |
| Adopt an existing RomM collection | **Settings → Library & Hub** | Point ROMarr at RomM's roms directory, keep DAT verification automatic, and pair with [Argosy Launcher](docs/ANDROID.md#argosy-launcher-and-frontend-integration). |
| Sync with Handhelds & Emulators | **Hub → Handheld Fleet** | Sync verified libraries to Android handhelds, Steam Deck, Batocera, RetroPie, and muOS with 1,200+ emulator presets. |

You can use a plain **folder** as your library. RomM, Gaseous, Retrom and other library integrations are optional. Your emulator or frontend plays the games; ROMarr handles finding, checking and importing files.

For the Linux desktop **Download & Play on this computer** preview with your own RomM
library and configured local emulator, see [RomM-On-Demand local play](docs/ROMM-ON-DEMAND.md).
The native engine is [RomM-On-Demand by joonboi and contributors](https://github.com/joonboi/RomM-On-Demand) (MIT). ROMarr caches the selected game before launching it; this is not instant streaming or an installable ROM Hub plugin.

Imports can be checked against DAT checksums. The result is **verified**, **bad dump**, or **unknown**. Without a matching DAT, a file is unknown; that does not mean it is damaged. **Rename on import** can use a verified single-file ROM's DAT name while keeping its source extension; unknown filenames are retained and existing files are not overwritten. For files already in your library, use the [rename preview and rollback guide](docs/EXISTING-LIBRARY-RENAME.md). Review each proposed change; multi-file disc sets and ambiguous matches are skipped.

## Editions & Screenshots

ROMarr shares one unified interface across browser deployments, Windows standalone, iOS/macOS, Android phones/handhelds, and [`ROMarr.app`](https://romarr.app). Captures below come from a live 76,064-game library (latest release: `v1.32.0`).

### Platform Editions & Authentication

| Edition | Highlights | Preview |
|---|---|---|
| **Browser Web UI** | 76,064 games cached across 73 platforms with cover art, fast filters, and status badges | ![ROMarr Browser Edition — 76,064 games across 73 platforms](docs/img/editions/romarr-browser-edition.png) |
| **Windows Desktop App** | Portable x64 WebView2 window, tray host, Cartridge player menu, and 1,220-entry Emulator Hub | ![ROMarr Windows Desktop Edition with Cartridge menu and Emulator Hub](docs/img/editions/romarr-windows-edition.png) |
| **Android App (Mobile & Handhelds)** | Bundled Chaquopy server plus HTTPS remote profile switching over mobile touch UI | ![ROMarr Android App connected to a remote server](docs/img/editions/romarr-android-edition.png) |
| **Android Slide-Out Drawer** | Touch navigation drawer with expandable hub sections and integrated Color Changer | ![ROMarr Android navigation drawer and theme controls](docs/img/editions/romarr-android-drawer.png) |
| **ROMarr.app Website** | Project landing page synced with real scored search results and live accent swatches | ![ROMarr.app landing page showcase](docs/img/editions/romarr-website-edition.png) |
| **Sign-In & OIDC SSO** | Built-in password/API-key authentication alongside external SSO providers such as Authentik | ![ROMarr sign-in and OIDC SSO screen](docs/img/editions/romarr-signin-sso.png) |

**OIDC signing:** Sign-in requires a verified ID token. Official amd64/arm64
Docker images include the verifier for asymmetric tokens. The Alpine arm/v7
image has no compatible PyPI wheels for that verifier; use an amd64/arm64
image or a supported source installation with cryptography for RS/ES tokens.
HS256 verification remains available with a configured client secret. If
verification was disabled, set ROMARR_OIDC_VERIFY_SIGNATURE=true in the
server environment (it takes precedence over saved settings). Recreate or
redeploy a container with that environment change, or restart a source
installation with it set, then try sign-in again.

### Vector SVG Branding & Live Color Changer

The separated vector icon ([`romarr-icon.svg`](docs/img/brand/romarr-icon.svg)) and stacked lockup dynamically bind to `var(--accent)` so the logo, wordmark, active navigation, and charts shift cleanly together in real time:

| Steel Blue (`#75adff`) | Warm Amber (`#f2a33c`) | Emerald Green (`#3ecf6d`) | Royal Violet (`#c084fc`) |
|---|---|---|---|
| ![Steel Blue accent theme](docs/img/editions/theme-blue.png) | ![Warm Amber accent theme](docs/img/editions/theme-amber.png) | ![Emerald Green accent theme](docs/img/editions/theme-emerald.png) | ![Royal Violet accent theme](docs/img/editions/theme-violet.png) |

### Library Discovery, Confined Plugins & Device Sync

| Feature | Preview |
|---|---|
| **Library Overview** — 76,056 files on disk, platform pills, genre/region/decade filters, and cover grid | ![ROMarr library view across 73 platforms](docs/img/library.png) |
| **Discover Shelf** — 42,210 metadata-matched games from your library with top-rated, hidden-gem, and franchise filters | ![ROMarr Discover shelf with 42,210 games](docs/img/discover.png) |
| **ROM Hub Plugins** — **171 live-verified subprocess plugins** (OS-confined on Linux unless opted out) across homebrew, emulators, chiptunes, mods (`curseforge`, `moddb`, `nexusmods`, `modrinth`, `thunderstore`, `gamebanana`), guides/tutorials (`gamefaqs`, `strategywiki`, `game-manuals`, `youtube-tutorials`), deals/compatibility (`protondb`, `cheapshark`, `speedrun-com`), and operator-configured BYO adapters | ![ROM Hub showing enabled plugins](docs/img/hub-plugins.png) |
| **Device Fleet & 1G1R Planner** — Non-destructive Igir sync plans and frontend exports for ES-DE, RetroPie, Batocera, Steam Deck, and Argosy | ![Device Fleet non-destructive 1G1R sync planner](docs/img/device-fleet.png) |

<details>
<summary>Tour more views: MCP AI Connector, Device Cards, Emulator Hub, Collections, Friends & System Telemetry</summary>

| View | Preview |
|---|---|
| **Device Profiles & Handheld Cards** | ![Device Fleet cards for ES-DE, RetroPie, Batocera, Steam Deck, and Android handhelds](docs/img/portal-fleet.png) |
| **AI Agents (MCP) Connector** | ![Authenticated MCP endpoint config for Claude Code, Codex, Hermes, and Antigravity](docs/img/ai-agents-mcp.png) |
| **Emulator Hub & Cartridge Setup** | ![Cartridge plug-and-play toolbar and 1,220-entry Emulator Hub](docs/img/emulators-cartridge.png) |
| **Ecosystem (Igir v5.8.1 & Backends)** | ![Igir v5.8.1 runner and RomM/Gaseous/Retrom/Gameyfin integrations](docs/img/ecosystem.png) |
| **Collections & Set Torrents** | ![1G1R DAT comparison and budgeted qBittorrent set acquisition](docs/img/collections.png) |
| **Statistics & Indexer Telemetry** | ![Library totals, platform imports, and grabs by indexer](docs/img/stats.png) |
| **Friends & Federation** | ![Confirmed peer invitations and 198,106-hash netplay verification](docs/img/friends.png) |
| **Browse Shared Friend Shelf** | ![Browsing a peer server library and adding titles to Wanted](docs/img/friend-library.png) |
| **Import Lists & Storefront Connectors** | ![One-click Steam, GOG, Epic, Battle.net, PlayStation, Xbox, and itch.io lists](docs/img/lists.png) |
| **Storefront Session Token Modal** | ![PlayStation session paste modal in dark Steel Blue UI](docs/img/connect-modal.png) |
| **Activity History** | ![Grabbed, ignored, and failed event trail with indexer sources](docs/img/activity-history.png) |
| **Notification Providers** | ![Discord, Slack, Webhook, ntfy.sh, Gotify, Telegram, Pushover, Apprise, and Notifiarr](docs/img/connect.png) |
| **Library Backends** | ![Configured library destinations and status checks](docs/img/libraries.png) |
| **System Health & GG Requestz** | ![Service health checks and GG Requestz webhook configuration](docs/img/status.png) |
| **Scheduled Tasks** | ![Automated import, missing search, RSS, list sync, and hash indexing tasks](docs/img/tasks.png) |
| **Live Process Logs** | ![Streaming service logs inside the web interface](docs/img/logs.png) |

</details>

## Install

### Choose a method

| Method | Best fit | Guide |
|---|---|---|
| **Unraid** | Unraid NAS & server arrays | [Install from Unraid Community Applications](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr) |
| **Docker Compose** | Most servers, NAS hosts, or Docker Desktop | [Quick start below](#docker-compose-quick-start) |
| **Windows app** | Windows 10/11 on x64 | [Download the Windows ZIP](docs/INSTALL.md#windows-app), extract it and double-click **ROMarr.exe**. No Python, PowerShell or .NET installation required. |
| **Native Apple app** | iPhone, iPad or Mac (Standalone or Remote) | [Join TestFlight Beta](https://testflight.apple.com/join/a4KFaVjZ) or see [Apple apps](#apple-apps) |
| **macOS, Linux & SteamOS** | Desktop PCs, MacBooks, Steam Deck & Handhelds (Non-Server) | [Standalone Desktop Launcher](docs/INSTALL.md#macos-linux--steamos-standalone-launcher-non-server-users): run `./scripts/start-desktop.sh` |
| **Android & Handhelds** | Android 7+ on ARM64/x86_64 (Odin, Retroid, phones, tablets) | [Join the beta testers group](https://groups.google.com/g/romarr-testers) (then [opt in](https://play.google.com/apps/testing/org.romarr.android)) or download APK from [Releases](https://github.com/BlizzHacker/romarr/releases). Embedded Chaquopy core, emulator handoff, and [Argosy Launcher](docs/ANDROID.md#argosy-launcher-and-frontend-integration) compatibility. Read [Android setup](docs/ANDROID.md). |
| **Proxmox LXC** | A Proxmox host | [LXC installer](docs/INSTALL.md#proxmox-lxc) |
| **Chrome / ChromeOS** | Standalone or with a ROMarr server | [Install from Chrome Web Store](https://chromewebstore.google.com/detail/njocldebnlelmbaolckbcagpjmlmeemg) or load unpacked from [`desktop/chrome-companion`](docs/CHROME.md#romarr-companion-extension) — scan any page for downloadable archives, media & magnets, crawl same-origin listings, download locally, or send to ROMarr (`POST /api/v1/release/push`). |
| **Linux/macOS source checkout** | Development or an existing Python host | [Source instructions](docs/INSTALL.md#from-source) |
| **Home Assistant add-on** | A Home Assistant installation | [Add-on instructions](docs/INSTALL.md#home-assistant); this packaging needs more field testing. |
| **Package Submissions** | Community Catalogs (TrueNAS, CasaOS, Flathub) | [Submission Directory & Registry Guides](docs/SUBMISSIONS.md) |

For Docker, have Docker Engine or Docker Desktop with Compose installed. Reserve port **6868** and choose where settings, downloads, and ROMs will live. ROMs and download space are usually much larger than the app itself.

### Apple apps

The [public TestFlight group](https://testflight.apple.com/join/a4KFaVjZ) currently offers macOS. iPhone and iPad access requires Apple beta review. Standalone iOS runs a local Python server without ROM Hub, plugin installation or media downloads. Remote mode connects to your own ROMarr server, where plugins are managed separately. The native web view restricts file downloads to configuration and support exports.

GitHub Actions builds, tests, and uploads signed Apple builds to TestFlight on macOS. See the [Apple build guide](desktop/apple/BUILDING.md) and the [release workflow](docs/RELEASING.md) for current distribution details.

### Docker Compose quick start

These commands are for a Linux or macOS shell, or an SSH terminal on your Docker host. They create a new folder library. If you already use RomM or another library, mount its real ROM directory instead of `./roms`.

```bash
mkdir -p romarr/config romarr/roms romarr/downloads
cd romarr
```

Save this as `compose.yaml` in that directory:

```yaml
services:
  romarr:
    image: ghcr.io/blizzhacker/romarr:latest
    container_name: romarr
    restart: unless-stopped
    ports:
      - "6868:6868"
    environment:
      PUID: 1000
      PGID: 1000
      UMASK: "002"
      TZ: Etc/UTC
      LIBRARY_KIND: folder
      LIBRARY_PATH: /roms
    volumes:
      - ./config:/config
      - ./roms:/roms
      - ./downloads:/downloads
```

Set `PUID` and `PGID` to the numeric owner/group of your ROM and download folders (`id -u` and `id -g` on Linux), then start:

```bash
docker compose up -d
```

Open **http://localhost:6868** on that computer, or **http://YOUR-SERVER-IP:6868** from another device. Set a password, then follow **Settings → Setup Guide** (`/#setup`). You can skip steps you do not need and reopen the guide later.

Already have a download client? Its completed files must be visible to ROMarr. If the client reports `/downloads`, both containers should use that path for the same files. A client in a different container is reached by its Docker service name on a shared network, or by its host's address; `localhost` inside ROMarr means ROMarr itself. [Path examples and troubleshooting](docs/GETTING-STARTED.md#paths-that-need-to-agree).

The image includes archive tools. **ROM Hub and its plugins are included on amd64, arm64 and armv7.** [Image tags, permissions, backup and updates](docs/INSTALL.md).

## Get your first result

**Already have ROMs?** Put one file in the mounted downloads folder, open **Manual Import**, and scan `/downloads`. Check the platform and verification result before pressing **Import**. [Walkthrough](docs/GETTING-STARTED.md#import-a-rom-you-already-have).

**Want automatic downloads?** Add a library, a download client and a search source in **Setup Guide**. Use **Interactive Search** for your first game so you can inspect the results before grabbing one. Follow it through **Queue** and **History**. [Walkthrough](docs/GETTING-STARTED.md#find-and-download-a-game).

**Want plugins?** Open **Hub → Plugins**, choose a plugin, click **Install**, and add a **ROM Hub** download client for searchable plugins. ROM Hub is the plugin host; each plugin adds a particular source or capability. [Available examples and exact steps](docs/PLUGINS.md). To see every feature and plugin in one list, open **Hub → All Capabilities**. [Capability directory](docs/CAPABILITIES.md).

## What else is included?

- Wanted lists and scheduled searches, with the reason shown when a release is rejected. A word in a game's own name, such as the "Crack" in *A Crack in Time*, no longer marks a console dump as a PC crack.
- Prowlarr, Torznab/Newznab and torrent RSS sources; external or standalone download clients (including built-in NNTP Usenet and companion [Mister Download Manager](https://github.com/anefzaoui/misterdownloadmanager) CLI/Remote BitTorrent—with exact single-file selection on release grabs—& multi-connection HTTP). TorBox and Real-Debrid can also take one game out of a MiNERVA collection torrent.
- DAT collection comparison, region/1G1R selection that follows your region order (an untagged Europe dump reads as English, as No-Intro names it), and staged acquisition from an existing qBittorrent set torrent.
- Exact duplicate audit, quarantine and restore; a preview comes before any move.
- RetroAchievements compatibility: one switch keeps SNES, NES, Game Boy, GBC, GBA, Master System, Game Gear and Genesis games on releases RetroAchievements supports. Downloads must be a supported release, Wanted → Repairs replaces an unsupported library file in one click (searching for the release, or building a supported patch from a clean base), and revision advice never trades a supported release away. [RetroAchievements guide](docs/RETROACHIEVEMENTS.md).
- Preview-first renaming for DAT-verified single files already in a library, with a saved restore journal.
- Multiple library destinations, with the Libraries page showing which library takes every platform without its own rule; notifications, import lists and frontend exports. A zip left beside the ROM it unpacked to counts as one game in a folder library. Libraries on a NAS see less traffic: ROMarr remembers file hashes across restarts, skips the after-import check when nothing on that platform is wanted, and leaves a download waiting for review alone until its files change.
- 43 add-on connection types as built-in plugins: Matrix, Teams, Signal, email, Plex, Jellyfin, Kodi, Home Assistant, MQTT, Uptime Kuma, Loki, PagerDuty and more. [All connections](docs/connections/README.md).
- Browse connected storefronts and ROMs, report devices, and find giveaways. [Owned games and launcher guide](docs/OWNED-GAMES.md).
- Game pages, a wishlist that saves games without searching, and monitoring you can switch on or off later. [Monitoring guide](docs/MONITORING.md).
- Game soundtracks found by title or picked from your music folder, uploaded into RomM's Jukebox with exact undo. [Soundtracks guide](docs/SOUNDTRACKS.md).
- A Switch Updates & DLC report; new updates and DLC are filed inside their game's folder where RomM finds them; plus NTSC/PAL and preferred-format release preferences. [Switch guide](docs/SWITCH-INVENTORY.md).
- NSZ to NSP conversion built in (no keys needed, every NCA verified), on demand from the Switch page or on import, plus NSP/XCI compression with your own keys through nsz. [NSZ tools](docs/SWITCH-NSZ.md).
- Switch package tools that replace Switch Army Knife: XCI/XCZ/NSP/NSZ conversions (NSP to XCI with your own keys), merging a game with its updates and DLC, splitting and joining for FAT32, firmware extraction and verification. [Switch package tools](docs/SWITCH-TOOLS.md).
- Base game, update and DLC handling for PlayStation 3/4/5, PSP, Vita, 3DS, Wii U, Switch, Xbox 360 and PC: search tells packs, updates and DLC apart, requests can ask for the update and DLC too, and imports file `<Title>/`, `update/` and `dlc/` the way RomM reads them. [Updates and DLC guide](docs/UPDATES-AND-DLC.md).
- Xbox 360 games as ISO or in the formats RGH/JTAG consoles and Xenia load from a drive: Games on Demand, Xbox Live Arcade and NXE-install packages (`<TitleID>/00007000/…` with their `.data` parts) and extracted `default.xex` folders. These import as a folder with their layout kept intact; when a download holds an ISO as well, the ISO is imported.
- ZIP, 7z, RAR and compressed TAR downloads, read without extracting unsafe paths.
- PS4, PS5 and PS Vita search/import formats, with [explicit playback and installation limits](docs/MODERN-CONSOLES.md).

Source access, available files, credentials and platform support vary. Check the result and the task history; a configured connection does not guarantee a particular game is available.

## Play with Cartridge

**Cartridge** is the dedicated player ecosystem for self-hosted game libraries, connecting seamlessly to [RomM](https://romm.app) or directly to **ROMarr's embedded RomM-API backend**. While ROMarr finds, verifies, and organizes your files, Cartridge provides controller-first frontends to browse, sync saves, and launch games across your screens:

| Platform | Client | Best Fit | Features & Downloads |
|---|---|---|---|
| **Windows** | [Cartridge for Windows](https://github.com/BlizzHacker/Cartridge) | Desktop PCs, laptops, and Windows handhelds (ROG Ally, Legion Go) | Embedded RomM console player, standalone window, no external browser required. [Download Portable EXE](https://github.com/BlizzHacker/romarr/releases/download/v1.8.0/Cartridge-Windows-Portable-0.2.0-x64.exe) or visit [BlizzHacker/Cartridge](https://github.com/BlizzHacker/Cartridge). |
| **Xbox** | [Cartridge for Xbox](https://github.com/BlizzHacker/Cartridge) | Xbox Series X\|S and Xbox One consoles | Native UWP/WebView2 gamepad experience, big-screen TV navigation, and EmulatorJS cores. Available on [Microsoft Store (App ID: 9MXC51W17LH4)](https://apps.microsoft.com/detail/9MXC51W17LH4) and [BlizzHacker/Cartridge](https://github.com/BlizzHacker/Cartridge). |
| **Android** | [Cartridge for Android](https://github.com/BlizzHacker/Cartridge) | Retro handhelds (Odin 2, Retroid Pocket, Anbernic), Android TV, tablets, phones | Gamepad-native launcher with bidirectional save-sync, rich metadata, on-demand downloads, and automated emulator handoff to RetroArch, Dolphin, PPSSPP, and NetherSX2. [Download APK from Releases](https://github.com/BlizzHacker/Cartridge/releases) or visit [BlizzHacker/Cartridge](https://github.com/BlizzHacker/Cartridge). |

You can use Cartridge alongside your existing setup or keep using your favorite frontend (Playnite, LaunchBox, ES-DE, Pegasus). The Windows desktop app's **Cartridge** menu and the setup guides link to all three clients.

## Community & Support

- **Security:** Read the [security policy](SECURITY.md) for private vulnerability reporting.
- **Discord:** Join the [ROMarr Discord server](https://discord.gg/ZVzTpDjNV7) for release help, plugin tips, and troubleshooting. You can also ask a public question in [GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions).
- **Open Collective:** Back ROMarr on [opencollective.com/romarr](https://opencollective.com/romarr) ([contributors badge](https://opencollective.com/romarr/tiers/backer/badge.svg?label=Backer&color=brightgreen)).

## Help and documentation

| Need | Read |
|---|---|
| First setup and a successful import | [Getting started](docs/GETTING-STARTED.md) |
| Usenet providers, indexers and failed searches | [Usenet setup and troubleshooting](docs/USENET.md) |
| Docker Desktop, NAS mounts and slow library scans | [NAS library guide](docs/NAS-LIBRARIES.md) |
| Safely rename existing library files | [Preview, selection and rollback guide](docs/EXISTING-LIBRARY-RENAME.md) |
| Installation, Windows, backups, updates and environment variables | [Install guide](docs/INSTALL.md) |
| Update channels, Nightly requirements and PR previews | [Update channels guide](docs/UPDATE-CHANNELS.md) |
| Everything ROMarr can do, in one searchable list | [Capability directory](docs/CAPABILITIES.md) |
| Plugin availability and installation | [ROM Hub guide](docs/PLUGINS.md) |
| Homepage and Homarr dashboard setup | [Dashboard widgets](docs/DASHBOARD-WIDGETS.md) |
| API, library routing, players and browser downloads | [Feature reference](docs/FEATURES.md) |
| Current work and requested features | [Roadmap](ROADMAP.md) |
| Test evidence and known validation gaps | [Proof notes](docs/PROOF.md) — dated records, not a guarantee for every integration |

If something fails, [open an issue](https://github.com/BlizzHacker/romarr/issues/new) with your ROMarr version, install method, the action you tried, and the relevant error or log. Remove passwords, API keys and webhook URLs. Existing-install settings are changed in the UI; most connection environment variables only seed the first run.

## Star history

[![Star History Chart](https://api.star-history.com/svg?repos=BlizzHacker/romarr&type=Date)](https://star-history.com/#BlizzHacker/romarr&Date)

## Contribute

Bug reports, documentation fixes and integration field reports are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. For code changes, install the [source environment](docs/INSTALL.md#from-source), install `pytest`, and run `python -m pytest tests/ -q`. The [CI workflow](.github/workflows/docker.yml) runs the suite and image smoke checks. How releases are scanned, signed and verified is in [docs/SUPPLY-CHAIN.md](docs/SUPPLY-CHAIN.md).

Source plugins live in [ROM Hub](https://github.com/BlizzHacker/rom-hub); see its [contribution guide](https://github.com/BlizzHacker/rom-hub/blob/master/CONTRIBUTING.md). ROMarr's API schema is available at `/api/v1/openapi.json` on your own install.

Help translate the interface on [Hosted Weblate](https://hosted.weblate.org/projects/romarr/interface/). See the [translation guide](docs/TRANSLATING.md) for locale rules and review.

### Acknowledgements

Thanks to the library, emulator and preservation projects ROMarr works with, and to [Radarr](https://github.com/Radarr/Radarr), [Sonarr](https://github.com/Sonarr/Sonarr), [Questarr](https://github.com/Doezer/Questarr) and [gamarr](https://github.com/JeremiahM37/gamarr) for ideas and familiar workflows.

NSZ to NSP conversion is built in and needs no keys; its file layouts follow [nsz](https://github.com/nicoboss/nsz) by Nico Bosshard and Blake Warner (MIT), with no nsz code included. Compressing to NSZ with your own `prod.keys` runs nsz itself when you install it: see [Switch NSZ tools](docs/SWITCH-NSZ.md).

Batch decompression and opt-in Switch NSZ/XCZ compression hand files to [Compressatorium](https://github.com/pacnpal/compressatorium) by pacnpal over its HTTP API, through the preinstalled [Compressatorium plugin](https://git.romarr.app/romarr/rom-hub-compressatorium); no Compressatorium code is included.

Before converting a library, ROMarr can preview the format each player wants, flag multi-disc playlists and companion files, estimate the saving, and verify every output before any original is touched: see [Converting a library](docs/CONVERSION.md). Its recommendations were written with reference to [rom-converto](https://github.com/DevYukine/rom-converto) by DevYukine (MIT).

ScreenScraper and SteamGridDB metadata are ported from MIT-licensed [RetroArr](https://github.com/RiDDiX/RetroArr), Copyright (c) 2026 RetroArr.

Demo and executable refusals, Usenet minimum age and retention, and complete-edition detection follow the behaviour of [Gamarr](https://github.com/gamarr-app/Gamarr); no Gamarr code is included.

Signed webhooks, notification links and NZB detection in Torznab feeds follow the behaviour of [Questarr](https://github.com/Doezer/Questarr); no Questarr code is included.

Standalone direct HTTP and BitTorrent downloads use [Mister Download Manager](https://github.com/anefzaoui/misterdownloadmanager) by anefzaoui (GPL-3.0-or-later), run as a separate program or over its Remote HTTPS API, with its settings in the optional external [Mister Download Manager plugin](https://git.moveweight.com/BlizzHacker/rom-hub-mdm); no Mister Download Manager code is included.
The preinstalled [Arcade Punks plugin](https://git.moveweight.com/BlizzHacker/rom-hub-arcade-punks) searches [Arcade Punks](https://www.arcadepunks.com)' public catalogue, and ROMarr downloads the NZB, torrent, Mega and Rapidgator links its members paste ([guide](docs/ARCADE-PUNKS.md)); no Arcade Punks content is included.

Soundtracks, the Switch report, wishlist monitoring and plugin start-up hardening build on MIT-licensed work from [romarrng](https://github.com/Squeaks72/romarrng), Copyright (c) 2026 MOVE WEIGHT.

MIT — [LICENSE](LICENSE). ROMarr is an independent project and is not endorsed by its integrations.
