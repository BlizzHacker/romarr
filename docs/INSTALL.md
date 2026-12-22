# Installing ROMarr

Use the [README quick start](../README.md#docker-compose-quick-start) for a small folder-based install, or choose a method below. After it starts, follow [Getting started](GETTING-STARTED.md) and the in-app **Settings → Setup Guide**.

ROMarr can import files you already have with only a destination folder. Searching and downloading new files also needs a usable source and a matching download client. RomM and other library servers are optional.

## Contents

- [What ROMarr needs](#what-romarr-needs)
- [Docker, in one command](#docker-in-one-command)
- [Docker Compose](#docker-compose) ← start here for a real install
- [Proxmox LXC](#proxmox-lxc)
- [Home Assistant](#home-assistant)
- [From source](#from-source)
- [Windows app](#windows-app)
- [macOS, Linux & SteamOS Standalone Launcher (Non-Server Users)](#macos-linux--steamos-standalone-launcher-non-server-users)
- [Raspberry Pi, Retro Punks Arcade & Handheld Setups](#raspberry-pi-retro-punks-arcade--handheld-setups)
- [Windows source install](#windows-source-install)
- [First run: claiming the install](#first-run-claiming-the-install)
- [The rule that catches everyone](#the-rule-that-catches-everyone)
- [Connect optional services](#connect-optional-services)
- [Configuration reference](#configuration-reference)
- [Where your data lives](#where-your-data-lives)
- [Backing up](#backing-up)
- [Upgrading](#upgrading)
- [Rolling back](#rolling-back)
- [Troubleshooting](#troubleshooting)
- [Uninstalling](#uninstalling)

---

## What ROMarr needs

ROMarr can start before any external service is configured.

| Goal | Requirements |
|---|---|
| Import an existing ROM | Source files ROMarr can read and a destination folder it can write |
| Search and download | A search source, a client matching its protocol, and a destination |
| Verify or compare a set | A DAT covering the selected system and access to your local files |

A folder destination works on its own. You can instead connect RomM, Gaseous, Retrom or another supported library backend. DATs, plugins, lists, notifications and players can be added later. [Plugin availability and setup](PLUGINS.md).

### What it needs from you

- A port. Default **6868**. (It was 7878 before 0.7 — that is Radarr's, and
  running both is the normal case.)
- Two paths that must agree with things outside ROMarr:
  - your **library root**, which your library server also has to scan;
  - your **download client's completed directory**, at the path *the client
    reports*.
  Nearly every install problem is one of these two. Both are explained below.

---

## Docker, in one command

Enough to see the UI and click around. Not enough to import anything — there
is no library or downloads volume here on purpose, so nothing can land in the
wrong place while you are still deciding.

```bash
docker run -d --name romarr \
  --restart unless-stopped \
  -p 6868:6868 \
  -e PUID=1000 -e PGID=1000 -e UMASK=002 -e TZ=Etc/UTC \
  -v /srv/romarr/config:/config \
  ghcr.io/blizzhacker/romarr:latest
```

Open <http://localhost:6868> and set a password.

Two details that are easy to get wrong and cost an afternoon:

- **`--restart unless-stopped` is not optional.** Without it ROMarr does not
  come back after a host reboot, and the first sign is a week of missed
  scheduled searches.
- **Use an absolute path for `/config`.** `-v ./config:/config` works on Docker
  Engine 23 and newer, and on anything older is rejected as an invalid volume
  name — relative bind sources are a compose feature that `docker run` only
  learned later.

When you are ready to import, move to compose rather than growing this command.

---

## Docker Compose

The recommended install.

```bash
mkdir -p /srv/romarr && cd /srv/romarr
curl -O https://raw.githubusercontent.com/BlizzHacker/romarr/main/docker-compose.yml
```

Create a `.env` beside it with your two host paths:

```ini
ROMARR_ROMS=/mnt/roms
ROMARR_DOWNLOADS=/mnt/downloads
```

Then:

```bash
docker compose up -d
docker compose logs -f      # ctrl-C when you see "ROMarr listening on"
```

Open <http://localhost:6868>.

### Why those two paths refuse to default

Every other setting in the compose file can be wrong and you will find out:
a bad Prowlarr key shows up red on the Settings page, an unreachable library
is reported as unreachable. The two volume paths are the exception, because
Docker **creates** a missing bind-mount source. A placeholder such as
`/path/to/roms` therefore produces a container that starts, reports healthy,
and files ROMs into a directory no library server has ever looked at — with
every indicator green.

So they have no default and compose stops:

```
error while interpolating services.romarr.volumes.[]: required variable
ROMARR_ROMS is missing a value: set ROMARR_ROMS to your library root on the
host, e.g. ROMARR_ROMS=/mnt/roms
```

That is the intended behaviour, not a broken file.

### The downloads path, specifically

Left side of the mount is the host. **The right side must be the path your
download client reports, character for character.** ROMarr asks the client
where a finished download is and then opens that path itself, so the two have
to agree.

- Files at `/mnt/downloads/complete` on the host, SABnzbd reports
  `/downloads/complete` → `- /mnt/downloads/complete:/downloads/complete`
- Client running on the host rather than in a container → it reports host
  paths, so both sides are identical: `- /mnt/downloads:/mnt/downloads`

Where to look it up: qBittorrent → *Options → Downloads → Save path*.
SABnzbd → *Config → Folders → Completed Download Folder*. ROMarr uses whatever
the client's API returns, which is that setting.

If the two genuinely cannot be made to match — a client on another machine —
leave the mount alone and add a **remote path mapping** under *Settings → Media
Management*:

```json
"remote_path_mappings": [
  { "remote": "/downloads", "local": "/mnt/downloads" }
]
```

Longest matching prefix wins, and the log records both the path the client
reported and what ROMarr resolved it to.

### PUID / PGID / UMASK

ROMarr writes ROM files that another application has to read. Set these to the
same user your library server runs as (`id -u` / `id -g`), or those files land
owned by root and your library either cannot read them or has to run as root
too.

Use the host's **numeric** IDs. For example, if `id media` reports UID `1028`
and GID `1009`, set `PUID=1028` and `PGID=1009`; setting `PGID=1010` makes new
ROMarr files group `1010`. `UMASK=002` is the default, producing files with
mode `0664` and directories with mode `0775` so that group can use them. A
stricter value such as `022` is supported.

Only `/config` is chowned. The library and downloads volumes are never touched:
they can be multiple terabytes on a NAS, a recursive chown at every boot would
take hours, and the ownership there is one you chose on purpose.

Because a bind mount exposes the same inode on both sides, an existing download
must retain the same numeric owner, group and mode before and after ROMarr
starts. The image smoke test verifies that invariant. User-namespace or NAS
ID mapping can display different IDs inside a container; in that case align the
Docker/Unraid mapping as well as `PUID`/`PGID`. ROMarr does not try to repair a
download by changing it.

If you run the container with `--user`, rootless Docker, Podman userns, or
Kubernetes `runAsUser`, PUID/PGID are ignored and logged as ignored — there is
nothing to drop to and no authority to chown with.

### GameVault

To file PC games into [GameVault](https://gamevau.lt), see [GameVault](GAMEVAULT.md).

### Kubernetes (Helm)

A chart lives in [`packaging/helm/romarr`](../packaging/helm/romarr/README.md):
one pod with a `Recreate` strategy, a Service on port 6868, a claim for
`/config` that survives `helm uninstall`, and optional claims for the library
and the completed-downloads folder.

```sh
helm install romarr ./packaging/helm/romarr \
  --set persistence.library.enabled=true \
  --set persistence.library.existingClaim=games
```

### Running behind Gluetun (`network_mode: "service:gluetun"`)

When routing ROMarr through a Gluetun VPN container, keep three rules in mind to avoid **"The connection was reset"** (`ERR_CONNECTION_RESET`) in your browser:

1. **Publish the port on the `gluetun` service, not on `romarr`.** Inside a shared network namespace, Gluetun owns the ports. To expose ROMarr on a custom port (for example `7878` or `8686`), either map `- "8686:6868"` on `gluetun` (keeping ROMarr on `6868` internally) or set `ROMARR_PORT: 8686` (or `WEBUI_PORT: 8686` / `PORT: 8686`) on `romarr` and map `- "8686:8686"` on `gluetun`.
2. **Allow your LAN subnet through Gluetun's firewall.** Set `FIREWALL_OUTBOUND_SUBNETS=192.168.0.0/16,10.0.0.0/8,172.16.0.0/12` (matching your home LAN) on the `gluetun` container so Gluetun does not drop or reset return packets to your browser or localRomM/Prowlarr instances.
3. **Keep `ROMARR_HOST=0.0.0.0` (the default).** Binding `127.0.0.1` inside a container prevents Docker and Gluetun from forwarding browser connections to ROMarr.

### Which tag to use

| Tag | What it is |
|---|---|
| `latest` | The newest published Stable release. |
| `nightly` | The most recent successful main-branch build. |
| `1.7.0` | The build for release `v1.7.0`. Pin a version when you want to choose when updates happen. |
| `1.7`, `1` | Moving aliases for the newest published release in that minor/major series. |
| `sha-<commit>` | A specific build, useful when comparing or rolling back. |
| `browser`, `<version>-browser` | Ubuntu 26.04 edition (Python 3.14) with the Playwright client for browser downloads; it still needs a browser host. |

Check the [latest release](https://github.com/BlizzHacker/romarr/releases) before choosing a fixed version. The version string alone may not identify a main-branch build; use its image digest/revision when reporting a problem. [Rollback instructions](#rolling-back).

The image is published for `linux/amd64`, `linux/arm64` and `linux/arm/v7`.
**The armv7 leg has never been booted by the maintainer** — it is built in CI
and the published image does contain the right things (32-bit ARM `python3.13`
and `bsdtar`, with `rom_hub` deliberately absent, which is why the Hub tab
reports plugins as unavailable there). A field report from a real 32-bit ARM
board is worth more than another CI build.

---

## Proxmox LXC

On a Proxmox VE host, as root:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/romarr.sh)"
```

It creates an unprivileged Debian 13 container, installs ROMarr into
`/opt/romarr` with a virtualenv, writes a systemd unit, starts it, and then
**waits for `/api/health` to answer before claiming success**. If it does not
answer, the script fails and tells you which `journalctl` to read.

Every default is overridable from the environment, so an unattended install is
one line:

```bash
CTID=123 DISK=8 RAM=1024 ROM_PATH=/mnt/roms \
  bash -c "$(curl -fsSL .../proxmox/ct/romarr.sh)"
```

| Variable | Default | |
|---|---|---|
| `CTID` | next free id | |
| `HOSTNAME_` | `romarr` | |
| `DISK` / `CPU` / `RAM` | `4` GB / `1` / `512` MB | |
| `BRIDGE` | `vmbr0` | |
| `STORAGE` | first **active** storage accepting `rootdir` | |
| `OSVERSION` | `13` | Debian |
| `UNPRIVILEGED` | `1` | |
| `ROM_PATH` | `/mnt/roms` | Also added to the unit's `ReadWritePaths` |
| `APP_PORT` | `6868` | |
| `REPO` | `BlizzHacker/romarr` | For forks |

The script is deliberately self-contained. It used to source community-scripts'
`build.func`, which then fetched `install/<app>.sh` from *their* repository —
so the documented command 404'd, and their rename from ProxmoxVE to ProxmoxVED
broke it once already. It now answers to nobody but this repo.

### What it refuses to do

It installs the latest GitHub *release*, falling back to `main`. Before it
declares success it checks the tree it unpacked actually contains
`romarr/auth.py`, and re-fetches from `main` if not.

That check is not theoretical: **v0.7.0 was tagged before authentication
existed**, so a release-tracking installer would have left an install whose API
answered anyone who could reach the port, on a service that queues downloads
and writes to the filesystem. See [SECURITY.md](../SECURITY.md#supported-versions).

If you see `no published release; using main`, that is normal and safe. It can
also mean GitHub rate-limited the lookup (60 requests/hour per IP,
unauthenticated) — the fallback is the same either way, and the auth check
still runs.

### Configuring it

Settings live in `/opt/romarr/.env`, mode 600. Edit it, then:

```bash
systemctl restart romarr
```

State is `/opt/romarr/romarr.json`. Logs are `journalctl -u romarr -f`.

**ROMarr runs as root inside that container.** The unit confines it —
`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, `ProtectHome`, and
`ReadWritePaths` limited to `/opt/romarr` and your ROM path — but there is no
unprivileged service user, so imported ROMs are written root-owned (mode 644,
so still world-readable). If your library server reads them over an NFS export
with `root_squash`, that is the thing to know.

---

## Home Assistant

In Home Assistant, go to **Settings → Apps → ROMarr** and select **Update** when available.


*Settings → Apps → Install app → ⋮ → Repositories*, add
`https://github.com/BlizzHacker/romarr`, install **ROMarr**.

It runs the same image Docker users run — ROMarr reads Home Assistant's
`/data/options.json` natively, so there is no add-on-specific build and no
drift between the two. Every option key is upper-cased into an environment
variable (`prowlarr_url` → `PROWLARR_URL`), which means anything in the
[configuration reference](#configuration-reference) can be set on the add-on
page even if it is not in the schema.

Set `romarr_password` before starting. ROMs default to `/media/roms`, which is
Home Assistant's `media` share — where a RomM or Jellyfin add-on can also see
them.

---

## TrueNAS SCALE Apps

The ROMarr TrueNAS templates set `ROMARR_INSTALL_METHOD=truenas` to show
TrueNAS update guidance. Set it in the app's environment when creating your own
configuration. Check for an update in **Apps → Installed → ROMarr**.
For a custom app pinned to an image tag, update the image setting in its TrueNAS
configuration. Deployments that only mount TrueNAS storage use the update
instructions for their own installation method.

---

## From source

Python 3.11 or newer and Git are required. These commands use a Linux/macOS shell and keep the app's state inside the checkout:

```bash
git clone https://github.com/BlizzHacker/romarr.git
cd romarr
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p config roms downloads
export ROMARR_DATA="$PWD/config/romarr.json"
export ROM_HUB_HOME="$PWD/config/rom-hub"
export LIBRARY_KIND=folder
export LIBRARY_PATH="$PWD/roms"
python -m romarr
```

Open <http://localhost:6868>. This runs in the foreground; Ctrl+C stops it. Keep the same environment variables when starting it again. To run unattended, configure your operating system's service manager with those paths and the virtual-environment interpreter.

ZIP handling is built in. Install `bsdtar` for supported `.7z` and `.rar` archives (`libarchive-tools` on Debian/Ubuntu, `libarchive` on Alpine/Arch, or `brew install libarchive` on macOS). GNU/BusyBox tar is not a substitute. For RAR releases split into volumes (`.part01.rar`, `.rar` + `.r00`, or `.001`), also install `unar` (`apt install unar`) or 7-Zip with RAR support (the official `7zz` from [its releases](https://github.com/ip7z/7zip/releases); Alpine's and Debian's `7zip` packages leave RAR out), on `PATH`. bsdtar reads one volume at a time, so it cannot join them. ROMarr uses 7-Zip or unar for every `.rar` when one is installed; the browser image ships `unar`. ROM Hub is optional and has [separate installation instructions](PLUGINS.md#add-rom-hub-to-a-source-or-lxc-installation).

`.env.example` documents additional environment options. Python does not automatically load a `.env` file; source it or supply an environment file through your service manager. Configure connections in the UI after first startup.

## Optional Bonjour/mDNS LAN advertising

Source installs can opt into announcing the server as `_romarr._tcp.local.`
on one LAN interface. It is off by default. With the same Python environment
that runs ROMarr:

```sh
python -m pip install -r requirements-mdns.txt
```

Set `ROMARR_MDNS=1` and `ROMARR_MDNS_ADDRESS` to the server's **actual private
LAN IPv4 address**. The HTTP listener must bind that address or all IPv4
interfaces; loopback-only and private-access mode do not advertise. Claim the
install and keep ROMarr authentication enabled before advertising. Use only a
LAN you trust. Use HTTPS where possible, and verify the server's identity
before entering credentials: mDNS records are discovery hints, not proof of
identity. If ROMarr was configured to use native HTTPS but falls back to HTTP,
advertising is refused.

The record contains one LAN address, the actual listener port, scheme and
root path. It contains no account, library details, pairing code or API key.
It creates no additional HTTP route and does not change firewall, router,
authentication or proxy settings. Clients on the same multicast segment
can see the record; VLANs, isolated Wi-Fi and Docker bridge networks may
block it. Do not forward or reflect it beyond the intended network.

The stock image and native bundles do not install the optional **server**
dependency. In the Windows desktop app, open **Connections**, then **Find on LAN**
to ask Windows for local ROMarr advertisements. Pick an address you recognize
and choose **Use address** to fill the address field, then choose **Connect to
server** separately. Discovery neither connects nor signs in, and does not
override certificate checks. When an HTTPS service uses a DNS-name certificate,
enter its verified hostname manually rather than using the discovered IP.
Use the same manual path if network policy prevents discovery.

On Android, open **ROMarr menu → Find LAN servers** to look for HTTPS ROMarr
servers on the same Wi-Fi. Choose a result, verify the displayed address, and
save it under a new profile name. Connect through **Servers…** separately.
If the certificate names a hostname instead of the advertised IP, enter the
verified hostname manually. Android discovery and address review were tested
on a physical Galaxy S24 FE. The Windows address-suggestion flow has fixture
coverage.

## Windows app

![ROMarr Windows Desktop App showing Cartridge menu and Emulator Hub](img/editions/romarr-windows-edition.png)

Download the portable **Windows 10/11 x64** app. The package contains the native Windows window, embedded WebView2 interface, Python backend, ROM Hub and Git. No Python, PowerShell, Docker, .NET or separate browser installation is required to use it.

1. Open [ROMarr releases](https://github.com/BlizzHacker/romarr/releases/latest) and download **`ROMarr-1.8.0-win-x64.zip`** (choose the matching version on later releases).
2. Extract the **whole ZIP** to a folder you own. Keep `ROMarr.exe`, `backend`, `browser` and `git` together. Do not open the EXE from inside the ZIP.
3. Double-click **ROMarr.exe**. Choose your data folder and ROM library folder, then click **Start ROMarr**.
4. Set your ROMarr password in the embedded interface. Follow **Settings -> Setup Guide**. Choose **I already have ROMs** to start with an existing collection.
5. Add your connections and plugins when needed. The **Cartridge** menu offers optional player downloads for Windows, Xbox, and Android (Argosy Launcher); none are required for ROMarr, but they provide seamless frontends to play your library across desktop, console, and handheld screens.

The app listens on `127.0.0.1:6868` by default. Its native window has folder pickers, Start/Stop, a port setting, data/log access and help links. Closing it stops the backend it started. It does not run as a Windows service or start automatically with Windows.

The default data folder is `%LOCALAPPDATA%\ROMarr`; the desktop preferences file is `%LOCALAPPDATA%\ROMarr\desktop.json`. The default ROM folder is `%USERPROFILE%\Games\ROMs`. Select another drive before starting if that is where your collection belongs. Changing the data folder selects a separate installation's settings; it does not move existing data.

To update, close ROMarr, extract the new release into a fresh application folder and open its `ROMarr.exe` with your existing data and library paths. Keep those data/library folders. Back up the data folder before an update. Fixed WebView2 is included and updates with the application package.

Windows checks build the actual app and run it with external Python and Git removed from `PATH`. They check the native window, embedded sign-in/setup guide, API protection, bundled plugin installation and settings after restart. Check the release's linked run and proof for its exact results; real hardware and every external integration need their own field reports.

The **unsigned MSIX** is for development and Store preparation. It is not a certified Microsoft Store release or a normal unsigned installation option. [Build and Store submission details](../desktop/windows/BUILDING.md).

## macOS, Linux & SteamOS Standalone Launcher (Non-Server Users)

For desktop users who want to run ROMarr on their Mac, Linux PC, or Steam Deck without managing Docker containers or manual virtual environments:

The standalone launcher (`scripts/start-desktop.sh`) automatically bootstraps an isolated virtual environment, configures loopback listeners, sets up your platform's native ROM directories, launches the backend, and opens your browser.

```bash
git clone https://github.com/BlizzHacker/romarr.git
cd romarr
chmod +x ./scripts/start-desktop.sh
./scripts/start-desktop.sh
```

### SteamOS / Steam Deck
- On Steam Deck (Desktop Mode), open Konsole and run `./scripts/start-desktop.sh`.
- It detects SteamOS automatically and maps default storage to `/run/media/mmcblk0p1/Emulation/roms` (MicroSD EmuDeck location) or `~/Emulation/roms` (internal storage).
- You can add ROMarr as a Non-Steam Game in Steam to launch it directly from Gaming Mode!

### macOS (Apple Silicon / Intel)
- Defaults configuration to `~/Library/Application Support/ROMarr` and ROMs to `~/Games/ROMs`.
- Uses system `open` to display the UI immediately.

---

## Raspberry Pi, Retro Punks Arcade & Handheld Setups

ROMarr connects directly to dedicated living room cabinets, Raspberry Pi micro-consoles, and mobile handhelds through the **Supportive Library Shell & Device Fleet** (`/api/v1/hub/fleet`):

| Platform / Setup | Typical ROM Path | Protocol / Sync Method |
|---|---|---|
| **SteamOS / Steam Deck** | `~/Emulation/roms/{platform}` | Local loopback / EmuDeck ES-DE gamelist.xml |
| **Arcade Punks / Batocera (x86 & Pi)** | `/userdata/roms/{platform}` | Network SMB (`\\batocera\share\roms`) / SSH rsync |
| **Raspberry Pi RetroPie** | `/home/pi/RetroPie/roms/{platform}` | SMB (`\\retropie\roms`) / SSH |
| **Snapdragon / Adreno Handhelds** (Odin 2, Retroid Pocket 4/5, Ayaneo) | `/storage/emulated/0/ROMs/{platform}` | Android MTP / MicroSD / RomM Argosy companion |
| **muOS / NextUI Handhelds** (Anbernic, Miyoo, TrimUI) | `/mnt/mmc/ROMS/{platform}` | Grout sync protocol / SSH |
| **Cross-Platform Handhelds** | Cloud / WebDAV | RetroArch WebDAV cloud saves & states |

In ROMarr, navigate to **Library Shell & Device Fleet** -> **Device Fleet** to audit existing scraped images, run Igir 1G1R deduplication against verified No-Intro/Redump DATs, and push updated `gamelist.xml` files.

For SSH and rclone, each generated plan has a private staging folder in the shell
operator's home, named `~/.romarr-stage-<device>-<id>`. Retrying a failed copy
uses a fresh attempt; it may temporarily require additional disk space. Only a
completed attempt is sent, and a successful send removes the staging data. To
abandon a plan, use its **Only if abandoning this plan: discard its local staging
copy** command. It removes only that plan's local staging, not device files.

A sibling `.claim` directory prevents concurrent commands. An empty claim remains
after sending or discarding so the old plan cannot be reused. If a shell is killed
or a plan is lost, generate a new plan. Inspect the exact staging and claim
directories before recovering space; never remove a claim while any command for
that plan is running, and never reuse a retired plan.

Remote plans also keep a private `~/.romarr-destination-<hash>` directory in
the same operator's home. Only the latest completed copy for that configured
SSH login/path or rclone target can send; a replacement also supersedes older
Mirror copies. Use the same shell account and exact destination spelling;
different aliases or machines do not share this state. Regenerate saved commands
from before this protection. A killed shell can leave a destination `lock` behind.
Before removing only that empty lock, verify that no copy or send for that
destination is running; preserve the destination's `current` file and never
reuse retired plans.

| Device Fleet Sync Planner | Handheld & Console Profiles |
|---|---|
| ![Device Fleet non-destructive 1G1R sync planner](img/device-fleet.png) | ![Device Fleet cards for ES-DE, RetroPie, Batocera, Steam Deck, and Android handhelds](img/portal-fleet.png) |

---

## Windows source install

This is the advanced source route. For normal use, choose the [Windows app](#windows-app) above. The source checkout includes a foreground PowerShell helper and requires Python 3.11+ and Git. Docker Desktop is another option if you already use it.

1. Install Python **3.11 or newer** and Git. Confirm `py -3 --version` and `git --version` work in PowerShell.
2. Clone the repository into a folder where you want the checkout and virtual environment to live.
3. Run the launcher. The example keeps state and ROMs on `D:`; choose existing locations appropriate for your PC.

```powershell
git clone https://github.com/BlizzHacker/romarr.git
cd romarr
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-windows.ps1 -DataDirectory D:\ROMarr\config -LibraryPath D:\Games\roms -OpenBrowser
```

The first launch creates `.venv-windows` in the checkout and installs the requirements. Later launches reuse it unless requirements change or you pass `-UpdateDependencies`. ROMarr listens on **127.0.0.1:6868** by default; open <http://127.0.0.1:6868> if a browser does not open. Keep that terminal running; **Ctrl+C** stops the app.

| Option | Purpose |
|---|---|
| `-DataDirectory` | State/settings directory; defaults to `%LOCALAPPDATA%\ROMarr` |
| `-LibraryPath` | Initial folder-library path; defaults to `roms` below the data directory |
| `-VenvDirectory` | Store the Python environment somewhere other than `.venv-windows` |
| `-PythonPath` | Select a particular Python executable |
| `-Port` | Use another local port |
| `-CheckOnly` | Prepare and check the environment without starting the server |
| `-OpenBrowser` | Open the local UI when launching |
| `-UpdateDependencies` | Refresh Python dependencies |

Use the same data directory for later launches. After setup, change the saved library destination under **Settings → Media Management/Libraries**; passing a different startup path does not silently replace a saved setting. The launcher prints where the state file lives.

ZIP imports need no extra archive program. `.7z`/`.rar` imports require a working `bsdtar` executable on `PATH`, and split RAR sets also need 7-Zip (checked on `PATH` and in `C:\Program Files\7-Zip` / `C:\Program Files (x86)\7-Zip`); test one small archive before importing a collection. Optional ROM Hub installation and Windows confinement limits are documented in the [plugin guide](PLUGINS.md).

The Windows CI smoke job is provided to check startup, authentication and state persistence on Windows; consult its result for the revision you use. It does not prove every external client, archive tool or filesystem share works on your PC. Use **Manual Import** for an existing library, and check one imported file before adding a whole collection.

---

## First run: claiming the install

ROMarr requires a credential. There is no open mode you can fall into by
forgetting to configure something.

A fresh install is **unclaimed**. The first visit asks you to set a password.
Once set, the install is claimed and later visits use the sign-in screen.
The password survives restarts. New installs then offer **Setup Guide**, where
you can choose existing-ROM import or automatic acquisition. Reopen it under
**Settings → Setup Guide** (`/#setup`) whenever needed. Your browser then holds an HMAC-signed, `HttpOnly`, `SameSite=Strict`
session cookie, so the credential is never kept in the page.

`POST /api/v1/setup` is open only while unclaimed and answers `409` afterwards
— a one-shot, not a standing unauthenticated password reset.

**To leave no unclaimed window at all**, claim it from the environment before
it serves a request. This is what a container template should do:

```yaml
ROMARR_PASSWORD: choose-something-long
```

### The API key

For scripts and other \*arrs. One is generated on first run. Three ways to
present it:

```bash
curl -H "X-Api-Key: $KEY"             http://localhost:6868/api/v1/game
curl -H "Authorization: Bearer $KEY"  http://localhost:6868/api/v1/game
curl "http://localhost:6868/api/v1/game?apikey=$KEY"
```

The query form exists for senders that cannot set headers; it will appear in
proxy logs, so prefer a header.

Where to find it:

- *Settings → General* in the UI, or
- `GET /api/v1/system/apikey` with an existing credential, or
- `settings._api_key` in the state file, if you have shell access and no way in.

Set `ROMARR_API_KEY` to pin it to a value you choose. Doing so also counts as
claiming the install.

**Locked out?** An API key also signs a browser in, via *Use an API key
instead* on the sign-in screen. So: set `ROMARR_API_KEY` in the environment,
restart, sign in with it, and set a new password.

TOTP is enrolled from *Settings → General* and applies to interactive sign-in
only. It deliberately does not gate the API key — a script cannot be prompted,
and a key is already a high-entropy secret.

---

## The rule that catches everyone

**Environment variables seed the configuration on the first run. After that,
the Settings page is the authority and the environment is ignored.**

This is deliberate — a decision you saved in the UI must not be silently undone
by a restart — but it means:

```bash
# For an established install, edit the connection in the web UI:
# Settings -> Download Clients -> your qBittorrent connection
```

Measured, not assumed: with a state file already written, starting the
container with `QBITTORRENT_URL`, `PROWLARR_URL` and `LIBRARY_PATH` all changed
to new values, `/api/v1/system/status` still reported the originals.

Once ROMarr has run once, change these on the **Settings** pages:

- download clients, indexers and libraries → *Settings → Download Clients /
  Indexers / Libraries*
- the library path → *Settings → Media Management*

The variables that are read on **every** start, and can be changed in the
environment at any time:

`ROMARR_PORT`, `ROMARR_DATA`, `ROMARR_PASSWORD`, `ROMARR_API_KEY`,
`ROMARR_AUTH` and the SSO set, `ROMARR_SSL_CERT` / `ROMARR_SSL_KEY`,
`ROMARR_PLAYERS`, `ROMARR_JSDOS_URL`, `ROMARR_EMULARITY_URL`, `LOG_LEVEL`,
`DAT_PATH`, the `MOONLIGHT_*` and `WOLF_*` set, `STREAM_SERVER_URL`,
`RETROARCH_NCI_HOST` / `RETROARCH_NCI_PORT`,
`GGREQUESTZ_URL`, `PUID`, `PGID`, `UMASK`, `TZ`.

ROMarr does tell you about this in the one case where it can be certain: if
the stored library path does not exist but the one in the environment does, the
status page says so and names the Settings page as the fix.

### Connect GG Requestz

Use the optional GG Requestz step in ROMarr’s Setup Guide to find this
handoff. If you do not have GG Requestz installed, see its
[official quickstart](https://github.com/XTREEMMAK/ggrequestz/blob/main/docs/setup/QUICKSTART.md).
The guide reports whether the service link is configured; it does not
send a test request, confirm delivery, or change approval settings.

Request delivery is configured on the **GG Requestz side**. ROMarr's
`GGREQUESTZ_URL` only adds and checks the link shown on the System page; it does
not tell GG Requestz where to send anything. Open **System → Status**, select
**Show Advanced**, and use **GG Requestz Webhook** to build the value. Add it to the GG Requestz
container and restart that container:

```env
REQUEST_WEBHOOK_URL=http://romarr:6868/api/v1/webhook/ggrequestz?apikey=<ROMARR_API_KEY>
```

The hostname `romarr` works only when the containers share a Docker network.
For Unraid or separate stacks, use the LAN address and published port, such as
`http://192.168.1.20:6868`. The URL must work from inside the GG Requestz
container, not merely from a browser.

GG Requestz 1.5+ sends the event only after the request is approved. Turn on
`request.auto_approve` if requests should flow immediately, or approve each one
in GG Requestz. The receiver is ROMarr itself; the `rom-hub webhook` commands
described for a standalone ROM Hub are not installed or needed in this image.

The query parameter is a credential because GG Requestz cannot attach an API
key header. Keep it private and use a trusted Docker network or HTTPS.

---

## Connect optional services

Start with only the pieces you need. **Settings > Setup Guide** links to the
same setup pages described below. ROMarr does not install external services,
enable plugins, submit requests, or start downloads just by opening the guide.

### Connect Prowlarr

1. Install Prowlarr on a host you manage using the [Servarr quick start](https://wiki.servarr.com/en/prowlarr/quick-start-guide).
   Add the indexers you're authorized to use and test them in Prowlarr first.
2. Find Prowlarr's API key under **Settings > General**. In **ROMarr >
   Settings > Indexers**, add **Prowlarr**, enter its base URL (including
   its configured URL base, if any), and put the key in the separate API key
   field. Don't add the key to the URL or paste it into logs or chat.
3. Select **Test** before saving. If the services run in separate containers,
   use the address ROMarr can reach, not ROMarr's own localhost. Use a
   private network or trusted HTTPS endpoint.
4. Configure a matching **Download Client** in ROMarr separately and test it.
   Prowlarr is a search source, not the client that transfers the files.
   If you already added the same source directly as Torznab or Newznab,
   choose one connection unless you intentionally want both.

### Pick the other pieces you need

| If you want to… | Start here | Confirm before relying on it |
|---|---|---|
| Import or verify files you already own | **Libraries** or **Manual Import** | Choose a destination ROMarr can read and, for imports, write; verify and preview before copying. |
| Connect RomM, Jellyfin/JellyEmu, Gaseous, Retrom or a different supported library | **Libraries** | Select the matching backend, confirm the address and library folder, and run the library test. |
| Use Torznab, Newznab, or torrent RSS directly | **Indexers** | Pick its protocol, confirm access and categories, then test. Don't duplicate an existing Prowlarr entry. |
| Transfer torrents, Usenet jobs or direct files | **Download Clients** | Test the matching client and confirm the completed directory is visible to ROMarr. See [the path rule](#the-rule-that-catches-everyone). |
| Add a plugin, emulator, or metadata provider | **Plugins**, or the matching settings page | Review the source, permissions and prerequisites before installing; use the plugin's supported test or preview. See [plugin setup](PLUGINS.md). |
| Accept requests from GG Requestz | **System > Status > Show Advanced > GG Requestz Webhook** | Configure delivery on the GG Requestz side. A saved URL does not prove webhook delivery. |
| Add a webhook or notification target | **Settings > Connections** | Keep credentials in the connection form. Use its test only when you intend to send a test notification. |

---

## Configuration reference

Every variable ROMarr reads. "Seeded" means first-run only — see
[the rule above](#the-rule-that-catches-everyone).

### Core

| Variable | Default | If it is wrong |
|---|---|---|
| `ROMARR_PORT` | `6868` | Nothing listens where you expect. Change the published port to match. |
| `ROMARR_DATA` | `/opt/romarr/romarr.json` (`/config/romarr.json` in Docker) | Points at a new file → a fresh, unclaimed install with a new API key. Points at an unreadable file → **ROMarr refuses to start** and says so, rather than overwriting it. |
| `LOG_LEVEL` | `INFO` | `DEBUG` for the full request trace. |
| `PUID` / `PGID` | `1000` / `1000` | Imported ROMs are owned by the wrong user; your library server may not be able to read them. Docker only. |
| `UMASK` | `002` | New files are not group-writable. Three or four octal digits; Docker only. Existing downloads are never rewritten. |
| `TZ` | `Etc/UTC` | Timestamps and schedule times are in the wrong zone. |
| `ROMARR_BACKENDS_DIR` | unset | Drop-in library backends. Operator-owned; the Proxmox updater never replaces it. |
| `ROM_HUB_HOME` | `/opt/romarr/.rom-hub` (`/config/rom-hub` in Docker) | Installed plugins live here. Inside the container filesystem rather than a volume means they are lost on every `docker compose pull`. |

### Authentication

| Variable | Default | If it is wrong |
|---|---|---|
| `ROMARR_PASSWORD` | unset | Unset is fine — the first visitor sets it. Set, it claims the install at startup with no setup screen. |
| `ROMARR_API_KEY` | generated | Setting it pins the key and claims the install. |
| `ROMARR_AUTH` | unset (password/key) | `forward` for SSO; `disabled` turns the gate off entirely, meaning **anything that reaches the port is in**, including a request that bypassed your proxy. |
| `ROMARR_TRUSTED_PROXIES` | unset | **Required for `forward`.** Without it anyone could send the identity header themselves. |
| `ROMARR_SSO_PROVIDER` | `authentik` | Also `authelia`, `cloudflare`, `oauth2-proxy`. |
| `ROMARR_SSO_USER_HEADER` / `_GROUPS_HEADER` | per provider | Override the provider's defaults. |
| `ROMARR_SSO_GROUP` | unset | Require membership of this group. |
| `ROMARR_SSL_CERT` / `ROMARR_SSL_KEY` | unset | Serve HTTPS directly. If the pair cannot be loaded ROMarr logs the error and continues on plain HTTP — check the log rather than assuming TLS is on. |

### Indexer

| Variable | Default | If it is wrong |
|---|---|---|
| `PROWLARR_URL` | unset | *Seeded.* No searches. The Settings page shows Prowlarr as unconfigured. |
| `PROWLARR_API_KEY` | unset | *Seeded.* Every search returns nothing; Prowlarr logs a 401. |

### Download clients

At least one is required to grab anything. All *seeded*.

| Variable | Default |
|---|---|
| `QBITTORRENT_URL` / `_USER` / `_PASS` | unset |
| `SABNZBD_URL` / `SABNZBD_API_KEY` | unset |
| `NZBGET_URL` / `NZBGET_USER` / `NZBGET_PASS` | unset |
| `QBITTORRENT_CATEGORY` / `SABNZBD_CATEGORY` / `NZBGET_CATEGORY` | `romarr` |

Only those three are seeded from the environment. **Every other client is
added from *Settings → Download Clients***, which builds its form from
`GET /api/v1/downloadclient/schema` — so the list below is what the page
offers, and it is the whole list.

**Torrent daemons** — qBittorrent, Transmission, Deluge, rTorrent, Synology
Download Station, aria2, Flood, Freebox Download, Hadouken, uTorrent /
BitTorrent, porla, Vuze, BiglyBT.

**Transmission** supports an optional download directory. ROMarr labels every
grab (`romarr` when the Label field is blank), and labels require RPC 16 or
later, so new grabs need **Transmission 3.0 or later**. Older daemons can pass
the connection test but will refuse grabs. An existing
unlabelled download can still import when exactly one active queue entry matches
its client and torrent hash. Completed multifile torrents must share a directory
within the download folder and have every file downloaded.

**Standalone engines (no external daemon needed)** —
- **Standalone BitTorrent (MDM)** & **Standalone Direct HTTP (MDM)** — powered
  by the companion open-source
  [Mister Download Manager](https://github.com/anefzaoui/misterdownloadmanager)
  (`misterdownloadmanager-cli`, GPL-3.0-or-later, invoked out-of-process or
  via Remote HTTPS against `misterdownloadmanager --headless`). Supports magnets,
  `.torrent` uploads, multi-connection HTTP (`-c 1..128`), and selective
  collection file downloads. On glibc Linux (x86_64) and Windows (x86_64),
  *Settings → Download Clients* offers a one-click SHA-256-verified installer
  into `<data_dir>/tools/mdm`; on Alpine/musl Docker images, connect Remote mode
  to a companion `misterdownloadmanager --headless` container.
  Once a mode is set on the preinstalled **Mister Download Manager (direct
  downloads)** plugin in *Hub → Plugins*, both MDM clients take their mode,
  remote URL, API token, category and connections from it, and saving either
  client updates the plugin (see [Plugins](PLUGINS.md)).
- **Standalone Usenet (NNTP)** — built-in pure-Python NNTP/NNTPS client with
  `.nzb` parsing, concurrent connections, yEnc CRC32 verification, and
  automatic missing-article retirement; needs only your Usenet host credentials.

**Debrid and cloud** — Real-Debrid, AllDebrid, Premiumize, TorBox,
Debrid-Link, Offcloud, put.io, Linksnappy. These do not run on your hardware:
the service fetches the release, ROMarr downloads the result into that
client's **Save Path**, and the importer reads it from there. Only what ROMarr
itself sent is ever touched — none of these services has a category to filter
on, so ROMarr keeps a dotfile of its own item ids beside the downloads. Give
each one its own Save Path if you run more than one.

**Usenet** — SABnzbd, NZBGet, NZBVortex.

You can enable Torrent and Usenet clients at the same time. ROMarr searches
enabled indexers together and sends each selected release to a download client
that accepts its protocol. Set up the corresponding indexers and clients for
each protocol under **Settings**.

**Blackholes** — Torrent Blackhole and Usenet Blackhole. No API and nothing to
connect to: ROMarr writes the `.torrent` or `.nzb` into a folder your client
watches, and reads what it finished out of another. That is how you use a
client this list does not name. Two things to know — a magnet is written as a
one-line `.magnet` file, which not every client reads, and nothing announces
the end of somebody else's write, so a finished item is only imported after it
has sat untouched for **Settle Seconds** (60 by default).

Notes on three of them:

- **Vuze and BiglyBT** speak the Transmission RPC through a plugin that is not
  installed by default. Vuze itself is no longer developed; BiglyBT is the
  fork that is.
- **uTorrent** cannot label a torrent added by URL, so ROMarr sets the label
  afterwards using the magnet's own infohash. A release grabbed as a
  `.torrent` link has no hash to use and lands unlabelled.
- **Freebox Download** needs an App Token, which is issued once after somebody
  authorises the app on the front panel of the box. ROMarr cannot do that part.

**Tixati is not offered**, and will not be: it has no API at all. Its web
interface is HTML forms, and reading its transfer list means regex-scraping a
page that is free to change with any release. Use the Torrent Blackhole with
Tixati's own watch directory instead.

The category does **not** have to exist in the client first — SABnzbd keeps an
undefined one verbatim and ROMarr still matches it. Define it there anyway if
you want its own folder or a post-processing script.

If a protocol has no client, releases of that protocol are ranked and then
refused. The Download Clients page names any protocol left uncovered.

#### TorBox

In **Settings → Download Clients**, add **TorBox**, enter the API key from
your TorBox settings and choose a writable **Save Path**. Click **Test** and
save the client. ROMarr sends magnets or uploads torrent files it retrieves
through Prowlarr, then stages finished files locally for verification and
import. Use a separate Save Path for each TorBox account.

Turn on **Cached torrents only** to skip torrents TorBox would need to fetch
from peers. **Seeding** defaults to the account setting. The other choices
request automatic seeding, seeding, or no seeding for this client. TorBox
applies its account and plan limits. [TorBox torrent options](https://api-docs.torbox.app/docs/torrents).

Known private tracker releases and torrent files marked private require
**Allow private tracker torrents**. Use that option only when your tracker
permits TorBox. A configured torrent client that permits private trackers
can handle those releases while TorBox handles public ones.

### Library

| Variable | Default | If it is wrong |
|---|---|---|
| `LIBRARY_KIND` | `romm` | Also `gaseous`, `retrom`, `folder`. |
| `LIBRARY_URL` | unset | *Seeded.* Required except for `folder`. |
| `LIBRARY_USERNAME` / `LIBRARY_PASSWORD` | unset | *Seeded.* Use a **dedicated** account, not your admin one — ROMarr only reads the library and triggers a rescan. |
| `LIBRARY_API_KEY` | unset | *Seeded.* Alternative to username/password. |
| `LIBRARY_PATH` | `/mnt/roms` | *Seeded.* The library root **as ROMarr sees it** — `/roms` in Docker. Wrong, and imports either fail or land where nothing scans. |
| `DAT_PATH` | unset | A directory of No-Intro/Redump DATs. Point it at a directory holding **only** DATs. Pointed at a ROM library it used to hang startup for ten minutes; it now scans three levels deep, stops after 40,000 files, and says on the status page that it stopped early — which is a warning, not a working configuration. |

The older `ROMM_URL`, `ROMM_USERNAME`, `ROMM_PASSWORD`, `ROMM_API_TOKEN` and
`ROMM_LIBRARY` names are still read, so an existing install needs no changes.
Do not set both names for the same thing — the new one wins.

### Optional integrations

| Variable | Default | |
|---|---|---|
| `GGREQUESTZ_URL` | unset | Request front-end, shown on the System page |
| `STREAM_SERVER_URL` | unset | Headless RetroArch. Read-only: ROMarr asks which platforms it can play, and reports PS2/GameCube/Wii/Dreamcast/3DS as playable instead of download-only |
| `RETROARCH_NCI_HOST` | unset | A real RetroArch's Network Control Interface (UDP; stock RetroArch has no HTTP API). Read-only by allowlist — `VERSION`, `GET_STATUS`, `GET_CONFIG_PARAM` — and it reports what is loaded, never which cores are installed, so it grants a stream route only to the platform whose game is running |
| `RETROARCH_NCI_PORT` | `55355` | RetroArch's own `DEFAULT_NETWORK_CMD_PORT`. Needs `network_cmd_enable = "true"` in retroarch.cfg |
| `MOONLIGHT_HOST` | unset | A Wolf, Sunshine or Steam Headless machine, e.g. `192.168.0.50` |
| `MOONLIGHT_KIND` | `wolf` | Also `sunshine`, `steam-headless`. Not sniffed — `/serverinfo` cannot tell them apart |
| `MOONLIGHT_USER` / `MOONLIGHT_PASS` | unset | Sunshine/Steam Headless admin credentials. Never written to the state file |
| `MOONLIGHT_CERT_FILE` | unset | Public PEM certificate of Sunshine, copied from the host over a trusted route and mounted read-only if containerized. Required for its default self-signed certificate; otherwise standard hostname and CA validation applies. Never copy the private key. |
| `WOLF_PIN_BASE_URL` | unset | Optional trusted HTTPS reverse proxy origin for Wolf's pairing page. The in-app PIN relay works without it. |
| `WOLF_SOCKET_PATH` / `WOLF_API_URL` | unset | Wolf's API is a UNIX socket — mount `wolf.sock`, or use the nginx proxy Wolf's own docs describe |
| `STEAM_HEADLESS_URL` | unset | The container's noVNC/neko desktop, surfaced as a link |
| `ROMARR_PLAYERS` | all four | `emulatorjs,ruffle,jsdos,emularity`, best first. `none` turns every browser route off. Empty means all four, not none |
| `ROMARR_JSDOS_URL` / `ROMARR_EMULARITY_URL` | unset | Where your own js-dos and Emularity live. Without one, ROMarr reports that the player *would* run a file and names the setting that would let it link there |
| `ROMARR_PUBLIC_URL` / `ROMARR_PEER_NAME` | unset / `ROMarr` | How a friend's server reaches this one. Peering is the only feature that needs ROMarr to know its own address |

---

## ROMarr Lite and private administration

ROMarr uses one package. **Lite** and **Full** are server profiles, not separate downloads. Lite is for organizing, importing and verifying existing files; it keeps automatic downloads off unless you opt in. Full shows the acquisition and integration setup, but does not itself configure a connector, install a plugin or turn on automatic downloads. Neither choice deletes or replaces existing library paths or credentials.

Choose the profile in the Setup Guide. Administrators may set `ROMARR_INSTALL_PROFILE=lite` or `ROMARR_INSTALL_PROFILE=full` to control the effective profile from the environment; it takes precedence over the saved choice. A fresh environment-configured Lite install defaults to a folder library unless `LIBRARY_KIND` is set. Installations without an explicit profile retain their previous behavior. Simple and Advanced are browser display preferences, not server profiles.

On a direct install, set `ROMARR_PRIVATE_ACCESS=1` to bind ROMarr to IPv4 loopback. Access it locally or via a trusted private tunnel. In Docker, use a loopback host port such as `127.0.0.1:6868:6868` for local administration, or a dedicated private Docker network for connections from other containers. Keep authentication enabled and verify the admin port is inaccessible from outside your private network.

For a public streaming or download site, self-host [Yarr.It](https://yarrit.com/games.html) and configure its selected game sources. Keep its connection to ROMarr server-side on the private network. Public sites are discoverable and service operators may see network metadata.

## Where your data lives

| | Docker | Proxmox LXC / source |
|---|---|---|
| Settings, history, API key, password hash | `/config/romarr.json` | `/opt/romarr/romarr.json` |
| Installed plugins | `/config/rom-hub/` | `/opt/romarr/.rom-hub/` |
| Credentials for other services | in the environment | `/opt/romarr/.env` (mode 600) |
| Drop-in backends | `ROMARR_BACKENDS_DIR` | `/opt/romarr/backends/` |
| ROMs | your library volume | your `ROM_PATH` |

**`romarr.json` is the whole install.** Everything else is either replaceable
(the code) or yours already (the ROMs). It is a single JSON file written
atomically — to a sibling temp file and renamed — so a crash mid-write cannot
leave truncated JSON that will not start.

### The ownership trap

If that file ends up owned by a user the container does not run as — an install
that once ran without `PUID`, or a backup restored with `cp` as root — ROMarr
cannot read it.

Older versions responded by starting from defaults and then saving over it: the
API key was regenerated, the history emptied, and **the install came back
unclaimed**, so the next person to reach the port set the password. One
`WARNING` line was the only sign.

That is now two guards. The Docker entrypoint chowns `/config` recursively and
refuses to start if the state file still is not readable; the application
refuses to start on an unreadable state file however it was launched, saying:

```
/config/romarr.json exists but cannot be read ([Errno 13] Permission denied).
This file holds the API key, the password hash and the request history;
starting from defaults would overwrite it and leave the install unclaimed.
Fix the ownership or permissions -- in Docker, PUID/PGID must own /config and
everything inside it -- and start ROMarr again.
```

A file that is *unparseable* rather than unreadable still starts from defaults,
because there is nothing left in it to preserve.

---

## Backing up

Two things, and only one of them is subtle.

**1. The state file.** Copy it while ROMarr is stopped, or accept that a copy
taken mid-write is a copy of the previous version (writes are atomic, so it is
never a torn file).

```bash
docker compose stop
cp /srv/romarr/config/romarr.json /somewhere/safe/romarr-$(date +%F).json
docker compose start
```

**2. Or use the API**, which produces a portable snapshot rather than a file
you have to find:

```bash
# Credentials stripped -- safe to email to somebody helping you debug
curl -H "X-Api-Key: $KEY" http://localhost:6868/api/v1/backup > romarr-backup.json

# With credentials -- treat this as a secret
curl -H "X-Api-Key: $KEY" "http://localhost:6868/api/v1/backup?secrets=1" > romarr-full.json
```

Restore either one:

```bash
curl -X POST -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \
     --data-binary @romarr-full.json http://localhost:6868/api/v1/restore
```

Verified round trip: back up, change a setting, restore, setting is back.

Two things the restore does that are worth knowing before you need them:

- Restoring a **credential-free** backup answers with a warning saying download
  clients, indexers and libraries will need their passwords again — and it
  blanks the API key. Your password still works; sign in and set a new key
  under *Settings → General*.
- A backup carries **settings**, not history. History lives in the same file
  but outside the backup payload — copy `romarr.json` if you want the events.

What you do **not** need to back up: the ROMs (that is your library server's
problem), the container, or `/opt/romarr` beyond `.env` and `romarr.json`.

---

## Upgrading

### Docker

If your Compose file pins a version tag or digest, choose the desired release
and image variant using [Which tag to use](#which-tag-to-use). Use the published
tag for that variant, or its digest from the official ROMarr container package,
and update the Compose image reference before pulling. Deployments on a moving
tag can keep their current image reference.

```bash
cd /srv/romarr
docker compose pull
docker compose up -d
```

Your `/config` volume carries settings, history and credentials across. Nothing
in the image is stateful.

`latest` tracks Stable releases. `nightly` tracks successful main-branch image builds. Pin a release version or
specific build when you want to choose when to update. Automatic container
updaters follow whichever moving tag you selected; back up `/config` first.

### Proxmox LXC

```bash
pct exec <ctid> -- bash -c "$(curl -fsSL https://raw.githubusercontent.com/BlizzHacker/romarr/main/proxmox/ct/update.sh)"
```

or the same `bash -c "$(curl ...)"` from inside the container.

It reports the version it is moving you from and to, copies `romarr.json`,
`.env`, `backends/` **and the running build** to `/opt/romarr-backup-<stamp>`,
refuses to install a tree without `romarr/auth.py`, replaces the `romarr/`
package rather than merging over it — a merge leaves modules that upstream
deleted sitting in an importable package, which is how a version reports itself
as new while still running old code — and if the new build does not answer
`/api/health`, **puts the old one back and restarts it** before telling you.

Delete the backup directory once you are happy.

### Home Assistant

The add-on store offers the update when the add-on version changes. The image
itself is the same one Docker users get.

---

## Rolling back

### Docker

Every build publishes a `sha-` tag, so any commit that was ever `latest` can be
pinned:

```bash
docker compose down
# in docker-compose.yml:  image: ghcr.io/blizzhacker/romarr:sha-5cb6a75
docker compose up -d
```

List what exists:

```bash
TOKEN=$(curl -s "https://ghcr.io/token?scope=repository:blizzhacker/romarr:pull" \
        | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
curl -s -H "Authorization: Bearer $TOKEN" \
     https://ghcr.io/v2/blizzhacker/romarr/tags/list
```

**A rollback is code-only.** If the version you are leaving wrote a setting the
older one does not understand, the older one drops it — unknown keys are not
stored — so roll back with a copy of `romarr.json` in hand.
If your newer release rebuilt the LaunchBox index, see
[LaunchBox index recovery](METADATA-CATALOGS.md#rolling-back-a-launchbox-index).

### Proxmox LXC

`update.sh` rolls itself back if the new build will not answer. To go back
later, by hand:

```bash
systemctl stop romarr
rm -rf /opt/romarr/romarr
cp -a /opt/romarr-backup-<stamp>/romarr /opt/romarr/
cp -a /opt/romarr-backup-<stamp>/romarr.json /opt/romarr/
systemctl start romarr
```

---

## Troubleshooting

Every entry here is a failure that actually happened, to this project or to
somebody running it.

### It will not start

| What you see | What it is | Fix |
|---|---|---|
| `romarr.json exists but cannot be read` then exit 1 | The state file is owned by a user the container does not run as. Previously this silently reset the install. | `chown -R 1000:1000` (your PUID/PGID) on the directory you mounted at `/config`. Do not delete the file. |
| `cannot change ownership of /config` | A read-only mount, or a filesystem that does not carry uids — some SMB/CIFS shares. | Mount `/config` from a directory the container can own, or run with `--user` so no chown is attempted. |
| `Error response from daemon: create ./config` | Docker older than 23 rejects a relative bind source. | Use an absolute path. |
| Container restarts in a loop, `exit=1` | Almost always the state-file permission error above — read the logs, the message names the file. | |
| `error while interpolating services.romarr.volumes.[]` | `ROMARR_ROMS` or `ROMARR_DOWNLOADS` is unset. Deliberate — see [above](#why-those-two-paths-refuse-to-default). | Put them in `.env`. |
| Proxmox: installed but not answering | The script already told you where to look. | `pct exec <ctid> -- journalctl -u romarr -n 50 --no-pager` |

### It starts, but nothing works

| What you see | What it is | Fix |
|---|---|---|
| Editing a URL in compose changes nothing | The environment seeds on first run only. | Change it on the Settings page. [Explained above](#the-rule-that-catches-everyone). |
| `ROM library: Not available /mnt/roms` | Either the volume is mounted somewhere else, or a path stored on first run outranks the environment. | ROMarr distinguishes these on the status page and names which one it is. If the stored path is the problem, fix it in *Settings → Media Management*. |
| `Download path does not exist` while the file is plainly there | The client reports a path ROMarr cannot see. | Make the container-side download path match what the client reports, or add a remote path mapping. |
| Results found, then refused | No download client speaks that release's protocol. | Add a torrent and/or usenet client — the Download Clients page names the gap. |
| Imported ROM never appears in the library | The rescan was refused. | RomM: grant the account task permission. Or the ROM landed outside the tree your library scans. |
| A RAR release split into volumes fails with "split RAR archive" | Neither 7-Zip with RAR support nor `unar` is installed; bsdtar reads one volume at a time. | Use the browser image, or install `unar` or the official `7zz` (see above). Alpine has no package that joins split RAR sets. |
| Every PlayStation / PS2 / Wii import fails on the archive | `bsdtar` is missing. Those sets ship as `.7z`, and busybox/GNU `tar` is not a substitute — ROMarr will not pretend otherwise. | Docker and the Proxmox installer include it. From source: install `libarchive-tools`. |
| Hub tab says plugins are unavailable | `rom-hub` is not installed. Every Docker image (amd64, arm64, armv7) and the Android app include it; a Homebrew or hand-made source install does not. | Elsewhere: `pip install "rom-hub @ git+https://github.com/BlizzHacker/rom-hub@02e9a1dbc7ebca5191b4a977233a4d6d0466ed4b"` |
| ROM imports but will not play in the browser | The platform has no emulator core in your library's web player. | Expected. The ROM is catalogued, not playable in-browser. |
| Scheduled jobs never run on a freshly rebooted host | Fixed in `5cb6a75`. "Never run" was recorded as time `0.0`, and `time.monotonic()` counts from boot on Linux, so on a machine with less uptime than the job's interval every job looked "not due". | Update. |

### Health and monitoring

`/api/health` answers `{"ok": true}` without a credential — that is what the
container `HEALTHCHECK` uses — and returns the full report, with library paths
and client URLs, only to an authenticated caller. The split exists because the
full report was free reconnaissance for anyone who could reach the port.

The healthcheck does catch a genuinely wedged process: `SIGSTOP` on the
container's main process moves it to `unhealthy` after three consecutive
failures, about 100 seconds.

**Docker does not restart an unhealthy container.** `restart: unless-stopped`
acts on the process *exiting*, not on the healthcheck failing. So `unhealthy`
is a signal for whatever you monitor with, not a self-heal. If you want a
wedged ROMarr restarted automatically, that is an autoheal sidecar or your
orchestrator's job.

### Getting a log

```bash
docker logs romarr --tail 200            # Docker
journalctl -u romarr -n 200 --no-pager   # Proxmox LXC / systemd
```

`LOG_LEVEL=DEBUG` adds the full request trace. The UI has a live tail under
*System → Logs*.

---

## Uninstalling

**Docker.** `docker compose down` stops it; add `-v` to remove named volumes.
The `./config` directory and your ROMs are not touched — delete them yourself
if you mean to.

**Proxmox LXC.** `pct stop <ctid> && pct destroy <ctid>`. That takes
`/opt/romarr` with it. If your ROM path was a bind mount from the host, the
ROMs survive; if it was inside the container's disk, they do not. Check with
`pct config <ctid>` before you destroy anything.

**From source.** Remove the checkout and `ROMARR_DATA`.

ROMarr never edits your library server's database and never deletes ROMs it
did not import, so removing it leaves the library exactly as it was.


## Unraid: choose the official package

Use the [official ROMarr listing](https://ca.unraid.net/apps/romarr-04jslct0riva81?q=romarr). Check that Repository is `ghcr.io/blizzhacker/romarr:latest` (or an official version tag). ROMarrNG is maintained separately and is not supported here. [Identify your build and read the support policy](OFFICIAL-DISTRIBUTION.md).

### LanCache prefill

If you run [LanCache](https://lancache.net), ROMarr can run
[SteamPrefill](https://tpill90.github.io/steam-lancache-prefill/) to download
your Steam games through it ahead of time. Install SteamPrefill where ROMarr
can run it, sign it in to Steam once yourself, then set its path under
Settings > General > LanCache prefill and press **Prefill now**. "What to
prefill" picks the games: only the ones chosen with `SteamPrefill
select-apps`, those plus games played or bought in the last two weeks
(`--recent --recently-purchased`), or every owned game (`--all`).

[EpicPrefill](https://tpill90.github.io/epic-lancache-prefill/) and
[BattleNetPrefill](https://tpill90.github.io/battlenet-lancache-prefill/) work
the same way: set their paths too, and sign each in once yourself. They take
`select-apps` or `--all`; the two-week option is Steam's only. Each tool only
downloads what is new or not cached yet, so a repeat run is quick.

Set **Schedule interval** to run every tool with a path, one after another,
every so many hours (0 keeps it manual). **Prefill now** runs one tool or all
of them. **Check the cache is used** looks up `lancache.steamcontent.com`, the
name Steam uses to find a LanCache, and says whether it points at the address
you set (or, with none set, at an address on your network). If it does not,
point your DNS at LanCache's DNS; [diagnostics.lancache.net](http://diagnostics.lancache.net)
checks the rest of the setup.

## Keep state in a database

ROMarr keeps its settings and state in `romarr.json` by default. To keep them in a database instead, set `ROMARR_DATABASE_URL` before starting ROMarr:

| Database | Example | Driver to install |
| --- | --- | --- |
| SQLite | `sqlite:////data/romarr.db` (four slashes for an absolute path) | none |
| PostgreSQL | `postgresql://romarr:password@db:5432/romarr` | `pip install "psycopg[binary]"` |
| MariaDB or MySQL | `mariadb://romarr:password@db:3306/romarr` | `pip install pymysql` |

The Docker images already include both drivers, so there is nothing to install there. The one exception is PostgreSQL on 32-bit ARM (`linux/arm/v7`), where psycopg publishes no binary driver; use SQLite or MariaDB on those devices. Also on `linux/arm/v7`: MySQL 8's default `caching_sha2_password` login needs either TLS or the `cryptography` package, which that image cannot include. Use MariaDB, connect with `ssl-mode=REQUIRED` or stricter, or give the ROMarr user `mysql_native_password`.

**TLS to the database.** Add the database client's own TLS options after `?` in the URL:

| Database | Options | Example |
| --- | --- | --- |
| PostgreSQL | `sslmode` (`disable`, `allow`, `prefer`, `require`, `verify-ca`, `verify-full`), `sslrootcert`, `sslcert`, `sslkey` | `postgresql://romarr:password@db:5432/romarr?sslmode=verify-full&sslrootcert=/certs/ca.pem` |
| MariaDB or MySQL | `ssl-mode` (`DISABLED`, `PREFERRED`, `REQUIRED`, `VERIFY_CA`, `VERIFY_IDENTITY`), `ssl-ca`, `ssl-cert`, `ssl-key` | `mariadb://romarr:password@db:3306/romarr?ssl-mode=VERIFY_IDENTITY&ssl-ca=/certs/ca.pem` |

Without options, ROMarr uses TLS when the server offers it but does not check the server's certificate. On any network you don't fully trust, use `verify-full` or `VERIFY_IDENTITY`. With `REQUIRED` or stricter, ROMarr refuses to start if the session isn't encrypted. For MariaDB/MySQL, `ssl-ca` on its own means `VERIFY_CA`, as in the mysql client. Misspelt or unknown options stop start-up instead of being ignored.

On the first start ROMarr copies `romarr.json` into the database's tables, reads them back to check them, and keeps the file as a backup. (Encrypted state, and a PostgreSQL database that is not UTF-8, get one document instead, which is not read back.) [DATABASE.md](DATABASE.md) describes the tables, updating, backups and going back. The Status line under Settings, General shows which store is in use, never with the password.

**One ROMarr per database.** Each instance keeps the whole state in memory, so two on one database would overwrite each other. Each one claims the database while it starts, and the last to claim it, normally the one you started last, owns it. An earlier one that is still running stops its scheduled work and can no longer save; it logs an error, and the Status line says so when you open the page. Stop it, or give it its own database. An update that overlaps the old and new container for a moment is fine: the new one takes over, and if it fails to start it gives the database back. The old one then saves its own state again, over anything the new one had saved. It cannot do that if it is killed outright while starting (`kill -9`, out of memory) or loses its connection to the database. If the one you want to keep still says it is not saving, restart it. ROMarr 1.30.2 and older do not check, so stop those before starting another instance.

## Share a cache between instances

Several ROMarr instances can share lookups, such as time-to-beat answers, through Redis or Valkey. Set **Redis address** (for example `redis://redis:6379/0`, or `rediss://` for TLS) and an optional password under Settings, General. If Redis stops answering, ROMarr carries on with its in-memory cache and tries Redis again after 30 seconds.

### Local Custom Script notifications

This Linux-only connection is **off by default** and administered from the
host, not the web editor. It runs as the unprivileged ROMarr service user.
Do not enable it for a root-run service or with ROMarr authentication disabled.
Native Windows is unsupported.

1. Provision a trusted local executable in the `scripts/` directory beside
   `ROMARR_DATA` (for example, `/config/scripts/notify-hook`). The directory
   must not be group- or world-writable. The file must be a regular read-only
   executable with no symlinks, hardlinks or set-ID bits. A root-owned,
   read-only volume is preferred. A filesystem mounted `noexec` stays
   non-executable; this feature will not override it.
2. Set these in the service environment and restart ROMarr:
   - `ROMARR_CUSTOM_SCRIPT_ENABLED=1`
   - `ROMARR_CUSTOM_SCRIPT_NAME=notify-hook` (basename only)
   - `ROMARR_CUSTOM_SCRIPT_SHA256=<lowercase SHA-256 from sha256sum>`
   - Optional: `ROMARR_CUSTOM_SCRIPT_EVENTS=grab,import,failure` (the default).
   Changing the script requires an operator to approve and update its digest.
3. Open **Settings → Connections** to confirm the hook is enabled. For an
   explicit test, send `POST /api/v1/connection/test` directly to the loopback
   listener with a trusted administrator client, the `X-Api-Key` header, and
   only `{"type":"custom-script"}` as JSON. The ordinary Test button never
   runs local scripts. Do not expose the local test through a reverse proxy.

Scripts receive only `ROMARR_EVENT_TYPE` (`grab`, `import`, `failure`, or
`test`) and `ROMARR_PLATFORM` (an official slug such as `snes`, or empty),
plus fixed `PATH` and locale values. ROMarr passes no arguments, inherited
secrets, event title, URLs, download paths or other message data. It does not
use a shell to launch the executable. Input and output are discarded and only
the exit code, timeout or safe validation message is logged. The hook runs one
process group at a time, with a five-second limit; overlapping events are
skipped rather than queued.

This is not a sandbox for arbitrary software. Only provision scripts you
trust to run as the service user. Do not have them detach processes, alter
ownership or permissions, or access credentials. Future multi-user deployments
must retain the host-only provisioning and explicit local administrator test.

### Opt-in encrypted state (Linux/POSIX preview)

This encrypts the entire persisted state document, including connection settings,
tokens, queue metadata and history. It uses AES-256-GCM with a separate key file.
It does not encrypt other applications, service logs, environment variables,
rclone/plugin stores outside the ROMarr state document, or older files and
database pages that were previously written in plaintext.

Use a source install (or an image you build with the optional dependency) and
install `requirements-state-encryption.txt` into the ROMarr environment. Stock
images do not explicitly install the optional encryption requirements. This
preview requires POSIX ownership and permission checks; **native Windows is
not supported**. Unsupported hosts or installs missing the optional package
refuse encryption before resolving or creating the key path, or opening state
storage. Installing the optional dependency does not enable Windows support.
Run the following as the account that runs ROMarr:

```sh
python -m romarr.state_crypto --create-key /private/romarr-keys
```

Set `ROMARR_KEYS_DIR=/private/romarr-keys` and `ROMARR_ENCRYPT_STATE=1` in the
service environment. The directory must be owned by the service account and
private (0700); the key must be a regular owner-only file (0600 or 0400). Keep
a separate protected copy of the key before changing the state. This command
does not overwrite an existing key. **Do not regenerate a missing key for an
existing encrypted store. Restore its original key instead.**

If `ROMARR_KEYS_DIR` is omitted the default is `keys/` next to the configured
state file. Use a separate directory or dedicated volume outside the data
backup scope when your backup system captures the entire config directory. A
filesystem backup that copies both the ciphertext and the key does not provide
this separation. Keep key and data backup access distinct.

- **Existing JSON:** Stop ROMarr and other writers. Make a rollback copy of
  the plaintext file in an appropriately protected location, not a hardlink.
  Use a regular state file, not a symlink. Only when you are ready, add `ROMARR_MIGRATE_PLAINTEXT_STATE=1` for one startup. The service
  validates the original document and atomically replaces it with ciphertext.
  Remove the migration flag afterward. The state key is still required.
- **Database:** Use a fresh, dedicated database. A fresh database can be
  initialized without a file or seeded from an authenticated, encrypted JSON
  file; the latter remains unchanged. This preview refuses in-place
  conversion of a plaintext database. Old database pages, WAL/binlogs and
  prior backups may retain plaintext even if a logical row is later replaced.
  SQLite was exercised in the preview; PostgreSQL and MariaDB use the same
  encrypted Store format but have not been integration-tested here. Use a
  single ROMarr writer during migration.
- **Backups:** The standard settings download and scheduled cloud settings
  exports in protected mode include only a limited set of basic
  preferences. Download **Backup with Credentials** for a sealed settings
  backup that requires the original key. Health snapshots contain the
  authenticated ciphertext from the currently used file or database. None
  includes the encryption key. For disaster recovery, test both the backup
  and the independently stored key on an isolated installation. A health
  snapshot is a state file, not a settings import.
- **Rollback and recovery:** Do not downgrade an encrypted store to a
  release without this feature, or disable encryption while using that
  store. Keep and secure the original rollback copy until your recovery
  test passes. Restoring the prior version requires using a separate copy
  of the original plaintext data; it will not include changes made since
  migration. There is no automatic plaintext downgrade or key recovery.
  The built-in LXC updater's plaintext queue preflight is not compatible
  with this preview; use a separately tested manual update and stay on a
  release that understands encrypted state.

An unreadable, unauthenticated or unsupported encrypted document fails startup
without being reset to an unclaimed install.

#### Share an Android server address

In **Settings → General → Pair a device**, enter the HTTPS server address and
select **Show pairing QR code**. Scan the code and copy the text from your QR
reader, or copy the link displayed in Settings. ROMarr generates the code
locally and includes only the server address.

The command `python3 scripts/android_pairing_link.py https://romarr.example.org`
prints the same pairing link. To use a copied link, in Android choose **ROMarr menu → Paste pairing invitation**, review the displayed HTTPS
origin, give it a new profile name, and select **Save address**. ROMarr saves the
address only; connect from **Servers…** and sign in separately. An invitation is
not a login credential. Keep normal TLS verification enabled.
