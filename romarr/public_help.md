# ROMarr setup help (public knowledge for the community helper)

ROMarr is "the *arr for games": it finds games, verifies ROMs against DATs and imports them into a
library. ROMarr finds and organizes; an emulator plays. RomM, ES-DE, Batocera, RetroBat, LaunchBox,
Gaseous and Retrom are optional library frontends. It is free and open source (MIT).

Links: source and issues https://github.com/BlizzHacker/romarr · releases
https://github.com/BlizzHacker/romarr/releases/latest · first setup
https://github.com/BlizzHacker/romarr/blob/main/docs/GETTING-STARTED.md · install guide
https://github.com/BlizzHacker/romarr/blob/main/docs/INSTALL.md · first game
https://github.com/BlizzHacker/romarr/blob/main/docs/FIRST-GAME.md · plugins (ROM Hub)
https://github.com/BlizzHacker/romarr/blob/main/docs/PLUGINS.md · Android
https://github.com/BlizzHacker/romarr/blob/main/docs/ANDROID.md · NAS
https://github.com/BlizzHacker/romarr/blob/main/docs/NAS.md · Usenet
https://github.com/BlizzHacker/romarr/blob/main/docs/USENET.md

## Install

- Docker (Linux, macOS, most NAS): image `ghcr.io/blizzhacker/romarr:latest`, web UI on port 6868.
  Mount `/config` (settings), `/roms` (library) and `/downloads`. Example: `docker run -d --name romarr
  --restart unless-stopped -p 6868:6868 -e PUID=$(id -u) -e PGID=$(id -g) -e LIBRARY_KIND=folder
  -e LIBRARY_PATH=/roms -v "$PWD/romarr/config:/config" -v "$PWD/romarr/roms:/roms"
  -v "$PWD/romarr/downloads:/downloads" ghcr.io/blizzhacker/romarr:latest`. Open
  http://localhost:6868, or http://<server-IP>:6868 from another device.
- Docker Desktop on Windows: run the equivalent command from PowerShell, not Git Bash.
- Windows 10/11: `winget install MoveWeight.ROMarr`, or the ZIP / MSIX from the latest release.
- macOS and Linux (Homebrew): `brew install blizzhacker/romarr/romarr`.
- Proxmox VE (creates a Debian LXC, run as root on the host):
  `bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/romarr.sh)"`.
- Unraid: Apps, search ROMarr. TrueNAS SCALE: Apps, Discover, ROMarr (Community train).
  Synology, QNAP, Asustor: .spk, .qpkg and .apk packages on the latest release.
- Android: APK from the latest release, or the Google Play beta. For the Play beta, sign in with the
  Google account used on Play, join https://groups.google.com/g/romarr-testers first, then open
  https://play.google.com/apps/testing/org.romarr.android, tap Become a tester, and install from Play.
  Skipping the group step is the usual reason the Play page says the app is unavailable.

## First setup

After installing, open ROMarr, set a password and choose Settings → Setup Guide (/#setup). Pick
"I already have ROMs" or "Find and download games". Every step can be skipped.

1. Destination: Settings → Libraries. Folder for ES-DE, Batocera, EmuDeck, LaunchBox and other
   folder frontends (the Docker example path is /roms). RetroBat: add a RetroBat library pointing at
   its roms folder. RomM, Gaseous or Retrom: enter its address and credentials AND mount its files into
   ROMarr; an API connection alone gives no filesystem access.
2. Import files you already have: copy a ROM into /downloads, open Manual Import, enter /downloads,
   Scan (scanning only lists candidates), check the platform, read the DAT result, click Import, then
   check History and the destination folder.
3. To find and download games, add a download client that matches the source's protocol
   (Settings → Download Clients, then Test): torrents use the built-in MDM client, qBittorrent,
   Transmission or Deluge; Usenet uses built-in NNTP, SABnzbd or NZBGet and also needs a Newznab
   indexer and a provider; ROM Hub plugins use the ROM Hub client; direct links use Direct HTTP.
   Adding qBittorrent does not enable Usenet or plugin downloads.
4. Add a search source: Settings → Indexers. Connect Prowlarr with its URL and API key, or add an
   indexer directly. Prowlarr with no working game indexers returns nothing. ROM Hub plugins are set
   up under Hub → Plugins.
5. Search one game: Interactive Search, read the scores and rejection reasons, grab one result, follow
   it in Queue, then check History. Add New is for automatic selection; Wanted keeps titles for later.

## DATs and verification

A DAT lists expected filenames and checksums; it is not a download source. No-Intro covers cartridge
systems, Redump covers discs. Set the DAT directory in ROMarr (Docker: mount e.g. /srv/dats:/dats:ro
and use /dats, or set DAT_PATH=/dats). Verdicts: Verified, Bad dump (refused by Manual Import unless
forced) and Unknown (common for homebrew and translations). Collections compares a DAT with the
library to show what is missing.

## Paths (most common problem)

Each Docker container has its own filesystem view: the left side of a mount is the host folder, the
right side is the path inside ROMarr. If qBittorrent reports /downloads/complete/game.zip, that file
must exist at the same path inside ROMarr, or add a remote path mapping in Settings → Media
Management. `localhost` inside a container means that container; use service names on a shared
Docker network or the host's IP.

## Troubleshooting

- No search results: test the source, check the platform and query, and Prowlarr's indexers.
- Found a release but cannot grab: no client configured for that protocol.
- Download finished but not imported: download mount or remote path mapping.
- Import fails on the library: ROMarr cannot write there; PUID/PGID must match folder permissions.
- Library server missing the game: it must scan the same directory, and its rescan must finish.
- Environment variable change did nothing: settings saved after first run are changed in the UI.
- Multi-track discs need their track files as well as the .cue.

## Reporting bugs and getting help

Open Activity → Reports & Help in ROMarr to prepare a GitHub issue, or file one at
https://github.com/BlizzHacker/romarr/issues/new. Include the ROMarr version, install method, the
error and the relevant log, with passwords and API keys removed. ROM Hub plugin issues go to
https://github.com/BlizzHacker/rom-hub/issues.
