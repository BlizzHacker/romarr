# ROMarr Architecture Audit & Evolution Pathway (v1.22 → v2.0)

*Last audited: 2026-12-06 (ROMarr `v1.21.7`)*

## 1. Current Codebase Size Audit (Hard Numbers)

ROMarr has grown rapidly from a single-file prototype into a full-featured retro game `*arr` platform with **6,700+ automated tests**:

- **Source (`romarr/*.py`):** `92,433` lines of Python
- **Tests (`tests/*.py`):** `78,672` lines of Python
- **Total:** `171,105` lines of Python

### Largest Source Files (Refactor Targets)

Over **35% of the entire source tree** currently lives in just 3 monolith files:

| File | Lines | Primary Responsibility Today | Target Decomposition |
| --- | ---: | --- | --- |
| `romarr/app.py` | `14,954` | HTTP router + `Service` god-object + scheduler + auth + SSE | Split into `romarr/api/` (route blueprints by domain), `romarr/service/` (domain services), and `romarr/scheduler.py` |
| `romarr/ui.py` | `12,251` | Entire SPA (HTML, CSS, JS) embedded in one Python module | Extract static assets to `romarr/static/` (ES modules + CSS partials) with a thin template loader; keep zero Node build requirement |
| `romarr/downloaders.py` | `5,712` | All BitTorrent, Usenet, and HTTP download client adapters | Split into `romarr/downloaders/` (`base.py`, `qbittorrent.py`, `transmission.py`, `sabnzbd.py`, `nzbget.py`, `deluge.py`, `rtorrent.py`) |
| `romarr/playability.py` | `2,573` | Playability, BIOS, and emulator readiness checks | Separate static catalog lookups from live filesystem/emulator probes |
| `romarr/hub.py` | `2,283` | ROM Hub CLI bridge, catalog registry, plugin safety | Extract catalog management (`hub_catalog.py`) from plugin execution (`hub_runtime.py`) |
| `romarr/clients.py` | `2,175` | RomM client + external API helpers | Move `Romm` into `romarr/libraries/romm.py` alongside `gaseous.py`, `retrom.py`, `jellyemu.py`, `folder.py` |
| `romarr/soundtracks.py` | `2,077` | Soundtrack matching, journal, merges, and watchlists | Split storage layer (`soundtracks_store.py`) from matcher/importer |
| `romarr/library.py` | `2,062` | Library scanning, DAT verification, and file organization | Extract verification pipeline (`verify.py`) and organizer (`organize.py`) |
| `romarr/libraries.py` | `1,698` | Pluggable library backends (`RomM`, `Jellyfin/JellyEmu`, `Gaseous`, `Retrom`, `Folder`, `RetroBat`, `Gameyfin`) | Convert into `romarr/libraries/` package with one module per backend |

---

## 2. Plugin Ecosystem Health Audit (56+ Plugins)

ROMarr is **100% standalone** (zero bundled or auto-preinstalled plugins) and connects via opt-in 1-click setup in Step 4 of the Setup Guide:

- **Official Clean Plugins (`https://git.romarr.app/romarr/`):** **36 / 36** verified with valid RPP v1 `manifest.toml` (**100% pass rate**).
- **Unofficial & Separated Downloader Plugins (`https://git.moveweight.com/BlizzHacker/`):** **17 / 17** runnable plugins verified with valid RPP v1 `manifest.toml` (**100% pass rate**); 3 remaining repos (`cdromance`, `coolrom`, `gamulator`) are intentionally documented as **ROMarr Capture browser-extension-only** sources (respecting site protections without bypassing bot challenges).
- **Multi-Mirror Resilience:** Both `romarr` and `rom-hub` are automatically mirrored every 30 minutes across **5 Git hosts** (GitHub, Self-Hosted Gitea `git.romarr.app`, GitLab, Bitbucket, Codeberg) and **3 multi-arch Docker registries** (`GHCR`, `Docker Hub`, `GitLab Container Registry`).

---

## 3. Four-Phase Modularization Pathway (Zero-Breakage)

Every refactor phase keeps all existing HTTP routes, CLI flags, SQLite schemas, and 6,700+ tests green:

1. **Phase 1 — Library & Downloader Packages (`v1.22`):**
   - Split `romarr/libraries.py` → `romarr/libraries/` (one file per backend: `romm.py`, `jellyemu.py`, `gaseous.py`, `retrom.py`, `folder.py`, `protocol.py`).
   - Split `romarr/downloaders.py` → `romarr/downloaders/` (one file per download client).
2. **Phase 2 — Route Blueprints out of `romarr/app.py` (`v1.23`):**
   - Extract route groups into `romarr/api/` (`library.py`, `hub.py`, `search.py`, `backlog.py`, `soundtracks.py`, `imports.py`, `system.py`) using a declarative route table that auto-generates `openapi.py` (eliminating route/OpenAPI drift forever).
3. **Phase 3 — Static Modular UI out of `romarr/ui.py` (`v1.24`):**
   - Move embedded HTML/CSS/JS out of `romarr/ui.py` into `romarr/static/` native ES modules (`app.js`, `library.js`, `hub.js`, `setup.js`, `backlog.js`) — zero bundler required, instant `node --check` per file, and easy community frontend PRs.
4. **Phase 4 — Service Decomposition & Plugin SDK Maturity (`v2.0`):**
   - Break the `Service` class in `romarr/app.py` into focused domain services (`ImportService`, `LibraryService`, `SearchService`, `SchedulerService`) with strict dependency injection and <800-line file ceilings enforced in CI.

---

## 4. Capability Evolution (Pure `*arr` Philosophy)

ROMarr stays laser-focused on being the best **acquisition, DAT verification, upgrade, organization, and library-orchestration `*arr`**, handing actual gameplay to dedicated frontends (**RomM**, **Jellyfin / JellyEmu**, **RetroBat**, **Playnite**, **Argosy**, **Grout**):

- **Shipped in `v1.21.7` – `v1.22`:**
  - Native **Jellyfin / JellyEmu** library backend (`jellyemu`) with `/Plugins` auto-detection, targeted library refreshes, and `/jellyemu/play/{itemId}` deep links (`#433`).
  - **Play-Status Backlog Tracker**, **Backlog Roulette** (`GET /api/v1/backlog/roulette`), and zero-key **ProtonDB / PCGamingWiki** links (`#434`).
  - **Dockhand & Portainer v2** template (`packaging/portainer/portainer-template.json`, upstream `Lissy93/portainer-templates#188`).
  - **5-host Git mirroring + 3 multi-arch Docker registries** synced every 30 minutes.
- **Next Up (`v1.22` – `v1.23`):**
  - Automatic **Revision & Quality Upgrades** (Beta/Proto → Retail, Rev 1 → Rev 2, bad dump → verified Redump/No-Intro).
  - **Library Doctor** health dashboard (orphan `.cue`/`.bin`, missing BIOS per system, uncompressed ISO/BIN space-savings estimator with optional `chdman` / `dolphin-tool` conversion queue).
  - **Nested-Zip Import Hardening** and **In-App Update Status** (crediting community forks).
