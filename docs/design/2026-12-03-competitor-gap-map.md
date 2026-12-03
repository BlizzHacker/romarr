# Competitor gap map, December 2026

**Date:** 2026-12-03
**Goal:** keep ROMarr ahead of every game *arr on features, usability and trust,
and be the first of them past 1,000 GitHub stars.
**Follows:** [Questarr absorption design](2026-08-10-questarr-absorption-design.md)
(August). Everything that document absorbed is treated as covered here.

## Who is in the race

Star counts and dates were read from the GitHub API on 2026-12-03.

| Project | Repository | Stars | Stack | Last push | Positioning |
|---|---|---|---|---|---|
| **ROMarr** | BlizzHacker/romarr | 473 | Python stdlib + requests | 2026-12-02 | Find, DAT-verify and organize; RomM-native |
| **Questarr** | Doezer/Questarr | 758 | Node/TypeScript, SQLite or Postgres | 2026-12-02 | *arr game manager, PC-first, v1.6.0 |
| **Gamarr** | JeremiahM37/gamarr | 75 | Go single binary | 2026-11-30 | Game and ROM search + download, safety scoring |
| **RetroArr** | RiDDiX/RetroArr | 27 | .NET + React | 2026-12-01 | Library manager with launching and browser emulation |
| **Gamarr** (Radarr fork) | gamarr-app/Gamarr | 21 | Radarr codebase | 2026-12-03 | "Radarr for games", PC-first |

Questarr is the only one ahead on stars, by 285. The other three are small but
ship ideas worth taking.

## Gaps, ranked by impact on users and stars

Impact is a judgement: **High** means it widens who can use ROMarr or is visible
on the first screen; **Medium** improves an existing flow; **Low** is niche.
"Absent" means a search of `romarr/`, `docs/` and `README.md` found nothing for it
on 2026-12-03. Re-check before building.

### Product

| # | Gap | Who has it | Impact | Notes for ROMarr |
|---|---|---|---|---|
| 1 | **Translated UI** (selector + string table) | RetroArr (7 languages) | High | `romarr/ui.py` is English-only. A `STRINGS` table keyed by language, with community-editable JSON per locale, opens the non-English *arr audience. Start with German, Spanish, French, Portuguese, Japanese, Chinese. |
| 2 | **Local release classifier** (game vs patch vs DLC vs crack-only vs demo) | Questarr (offline model, ships with the app) | High | ROMarr's scorer is rule-based. A tiny offline classifier (logistic regression over title tokens, pure Python, no new dependency) as an extra signal in `Judgement.why()` would cut wrong grabs on PC and modern consoles. Must keep the frozen-title regression tests. |
| 3 | **PC metadata: time to beat, ProtonDB tier, PCGamingWiki fixes, trending mods** | Questarr | Medium | Fits the game detail page next to existing IGDB/RAWG data. Cache aggressively; never block the page on these. |
| 4 | **Base / update / DLC as separate tracked slots, keep newest N updates** | Gamarr (Radarr fork) | Medium | Check `docs/UPDATES-AND-DLC.md` first; if updates are tracked but not retained by policy, add a retention rule per title. |
| 5 | **LanCache reconcile and Steam / Battle.net / Epic prefill** | RetroArr | Medium | Pairs with the new PC storefront support (1.21.0). Optional, off by default. |
| 6 | **Helm chart** | Questarr (`charts/`) | Medium | Kubernetes is mentioned in `docs/INSTALL.md` but there is no chart. A chart in `packaging/helm/` plus an Artifact Hub listing is a cheap new channel. |
| 7 | **Play journal and personal screenshot gallery per game** | Questarr | Low | ROMarr already has backlog roulette and statuses; a dated note log and an upload slot per game finish the "backlog" story. |
| 8 | **xREL.to release feed in Discover** | Questarr | Low | One more RSS source for scene release dates. |
| 9 | **Notifiarr notifier** | Gamarr (Radarr fork) | Low | One more notifier type in `notify.py`. |
| 10 | **GameVault library link** | Gamarr (Go) | Low | Another library backend next to RomM, Gaseous and Retrom. |

### Already ahead (keep saying so)

DAT verification against No-Intro/Redump, RomM/Gaseous/Retrom backends, ROM Hub
plugins, device fleet sync, federation and friends, native Windows/Android/
Homebrew/winget/NAS packages, 1,200+ emulator catalogue, ClamAV, Prometheus
metrics, TOTP/OIDC/ForwardAuth, Switch title handling, Proton/Lutris launchers,
browser play. None of the four competitors has DAT verification.

### Trust, discoverability and growth

| # | Gap | Who has it | Impact | Action |
|---|---|---|---|---|
| G1 | **"Star us" line and Star History chart in the README** | Questarr | High | One line under the hero, chart near the bottom. Questarr shows both. |
| G2 | **README opens with 19 badges before any text a newcomer reads** | — | High | Keep 5 (tests, release, downloads, Discord, Scorecard); move the rest to a "Works with" table further down. The tour GIF should be above the fold. |
| G3 | **GitHub Discussions is off** | — | Medium | Turn on Discussions (owner setting) for questions and show-and-tell, so issues stay actionable and the repo shows activity. |
| G4 | **OpenSSF Best Practices badge on the README** | Questarr (certified) | Medium | `docs/OPENSSF-BEST-PRACTICES.md` exists; finish the self-certification and show the badge. |
| G5 | **Listings** (awesome-selfhosted, awesome-arr, selfh.st, Artifact Hub for the Helm chart) | — | High | These are public submissions in Wade's name, so each needs his yes. |
| G6 | **Good first issues** | — | Medium | Label 5 to 10 small, well-scoped issues so contributors (and their stars) arrive. |

## Process: how this map stays current

The weekly competitor diff (see the routine proposals in the task report) reads
each competitor's README, CHANGELOG and releases since the last run, adds rows
here, and opens one issue per new High or Medium gap with the label
`competitor-gap`. A row is removed once ROMarr ships it, with the release
version in the commit message.
