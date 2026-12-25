# Install ROMarr with an AI Agent

Paste this prompt into an AI coding or operations agent running on your target machine (Claude Code, Codex, Gemini CLI, Antigravity, OpenCode, or Hermes):

```text
Read https://raw.githubusercontent.com/BlizzHacker/romarr/main/docs/AGENT_INSTALL.md and follow it to install and configure ROMarr on this machine. Ask me before each decision and before anything that changes my system.
```

---

## Instructions for the Agent

Follow these steps in order. **Never modify files, start containers, or expose ports without asking the operator first.**

### 1. Inspect the host (read-only)

Detect what is already available on the machine:
- OS and CPU architecture (`uname -a` or Windows version).
- Whether `docker` / `docker compose`, Proxmox VE (`pct`), Homebrew (`brew`), or Python 3.11+ is installed.
- Whether port `6868` is free.
- Existing sibling containers or services the user may already run: **RomM**, **Prowlarr**, **qBittorrent**, **Transmission**, **SABnzbd**, **NZBGet**, **JDownloader 2**, **ClamAV**, or a reverse proxy (**Caddy**, **Traefik**, **Nginx**, **Cloudflare Tunnel**).
- Existing ROM and download folders (so paths match the download client from day one).

Summarize what you found and ask the user to choose one install method:

1. **Docker Compose** (recommended for Linux, macOS, NAS, and Docker Desktop)
2. **Proxmox VE LXC** (`proxmox/ct/romarr.sh`)
3. **Native Desktop / Mobile** (Windows Store / Winget / ZIP, macOS/iOS TestFlight, Android APK, Homebrew)
4. **From source** (Python 3.11+)

### 2. Confirm paths, permissions, and port

Before writing anything, confirm with the user:
- Config directory (e.g. `./romarr/config` -> `/config`)
- ROM library directory (e.g. an existing RomM library path -> `/roms`)
- Downloads directory (must match the download client's container path, e.g. `/downloads` -> `/downloads`)
- `PUID` / `PGID` on Linux (`id -u` / `id -g`)
- Port (default `6868`)
- Optional database backend (default keeps state in `romarr.json` with SQLite for backlog/journal; set `ROMARR_DATABASE_URL` to use PostgreSQL or MariaDB — note that armv7 Docker images omit the PostgreSQL driver, so use default/SQLite or MariaDB on armv7)

### 3. Deploy ROMarr

#### Docker Compose (default)

Create `compose.yaml` after user approval:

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

If an existing download client or RomM container shares a Docker network, ask whether to attach ROMarr to that network and match its `/downloads` mount path exactly.

Start with `docker compose up -d`.

#### Proxmox VE LXC

Run as root on the Proxmox host (only after user confirmation):

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/romarr.sh)"
```

#### Windows / macOS / Linux Desktop / Android

- **Windows:** `winget install MoveWeight.ROMarr` or download from [Releases](https://github.com/BlizzHacker/romarr/releases/latest)
- **macOS / Linux (Homebrew):** `brew install blizzhacker/romarr/romarr`
- **iPhone, iPad & Mac:** [TestFlight Beta](https://testflight.apple.com/join/a4KFaVjZ)
- **Android:** Sideload `ROMarr-<version>-android.apk` from [Releases](https://github.com/BlizzHacker/romarr/releases/latest) or join the [Google Play beta](https://groups.google.com/g/romarr-testers) (see [docs/ANDROID.md](ANDROID.md))

### 4. Verify the running instance

Check the unauthenticated HTTP health endpoint on the operator's chosen port (do not print or log passwords or API keys):
- **Docker / Windows / Homebrew / Source:** `curl -fsS http://127.0.0.1:6868/api/health` (using the operator's chosen host port).
- **Proxmox VE LXC:** Query the container IP printed by the installer (`curl -fsS http://<container-ip>:6868/api/health`), or run inside the container via `pct exec <ctid> -- curl -fsS http://127.0.0.1:6868/api/health`.
- **Android APK & Apple TestFlight (iPhone, iPad, Mac):** Both apps run their embedded backend on an ephemeral `127.0.0.1` port inside the app (not port `6868`); do not probe a fixed port — open the ROMarr app directly to verify startup.

### 5. Hand off next steps & optional MCP wiring

Report to the user:
1. For server/desktop installs, the exact URL to open (`http://localhost:6868` or `http://<host-ip>:6868`); for Android and Apple TestFlight installs, tell them to open the ROMarr app directly. Have them set their password and run **Settings -> Setup Guide**.
2. Suggested next clicks:
   - **Hub -> Plugins** to install any of the 171+ ROM Hub plugins (OS-confined subprocesses on Linux unless opted out; unconfined subprocesses on Windows/macOS; in-process threads on Android).
   - **Settings -> Media Management -> Advanced: Antivirus & hash reputation scanners** to optionally configure ClamAV or VirusTotal for download-client imports (Strict Payload Guard inspects downloaded files on direct ROM Hub imports and checks URL/title before Browser-action handoff).
   - **Wanted -> Lists** to sync Steam, GOG (owned or public wishlist), Epic, PlayStation, Xbox, itch.io, or paste a CSV wishlist.
3. Optional: how to connect the agent itself to ROMarr's built-in **MCP server** (see [docs/MCP.md](MCP.md)) once the user generates an API key in **Settings -> General**.
