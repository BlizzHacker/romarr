# Keeping up with RomM

RomM releases often: alpha and beta builds lead up to each stable release, and
a `nightly` image tracks its main branch. ROMarr follows it automatically.

## What runs

`.github/workflows/romm-compat.yml` runs every six hours, on demand, and on any
pull request that touches ROMarr's RomM code. Each run:

1. Lists RomM's release tags (`scripts/romm_contract/romm_releases.py matrix`)
   and picks the builds to test: the newest stable release, the newest alpha,
   beta or rc when it is newer than that stable, the oldest supported release
   (the floor in `romarr/romm_compat.json`), and RomM's `nightly` image.
2. Starts each build with MariaDB (`scripts/romm_contract/start_romm.sh`) on a
   two-game library, then runs ROMarr's real RomM clients against it
   (`scripts/romm_contract/contract.py`): first-admin setup, sign-in, write
   token, library scan, counts, platforms, games, hashes, Friend Library pages
   and ROM downloads, Handheld Sync platforms, BIOS downloads and collections,
   rom-hub's RomM client, and soundtrack upload, download and delete.
3. On the schedule only:
   - a stable, pre-release or floor build that fails opens the issue
     **RomM compatibility check failed** (or comments on it), and a run that
     passes everything closes it again;
   - a new RomM release that passes, or one that fails, is written to
     `romarr/romm_compat.json` through a pull request opened with `RELEASE_PAT`.
     The same checks run on that pull request before it can merge;
   - RomM nightly failing is a warning in the run summary, never an issue.

Run one RomM build by hand: **Actions → romm-compat → Run workflow**, with a tag
such as `5.6.0-beta.1` or `nightly`.

Locally, with Docker:

```bash
bash scripts/romm_contract/start_romm.sh 5.5.2 /tmp/romm
python3 scripts/romm_contract/contract.py --url http://127.0.0.1:8089 --expect-version 5.5.2
bash scripts/romm_contract/stop_romm.sh
```

## What users see

ROMarr's health page asks each connected RomM for its version and compares it
with `romarr/romm_compat.json`:

| RomM version | Health page |
| --- | --- |
| Tested, or an older stable at or above the floor | Nothing |
| Newer than anything tested, or an untested alpha, beta or rc | Info: not yet tested, most likely fine |
| Below the floor (currently 5.5.2) | Warning: RomM refuses the library scans ROMarr asks for after an import or leaves scanned ROM file rows empty |

`5.5.2` is the current verified floor (RomM `5.4.0`'s quick scan leaves `rom_files` empty so `/api/roms/{id}/content/` returns 404 and soundtrack uploads return 500).
| Listed under `known_broken` | Warning: name the last tested release |
| A nightly or custom build | Nothing, since there is no release to compare |

## The floor

RomM 5.4.0 added the scan endpoint (`POST /api/tasks/scan`) that a token can
call. RomM 4.9 and 5.0–5.3 refuse an API-requested library scan, so imports
only appear after RomM's own schedule. Everything else still works there, but
5.4.0 is the oldest release the checks pass on.

## What the owner sets up

- `RELEASE_PAT` (already used by the release pipeline). Without it the workflow
  still tests and opens issues, but it only warns instead of opening the
  record pull request, because a pull request opened with the workflow's own
  token never starts the required checks.

## Jellyfin and JellyEmu

ROMarr can also read a Jellyfin library with the
[JellyEmu plugin](https://github.com/Jellyfin-PG/JellyEmu). Configure Jellyfin's
server URL and API key under **Settings → Libraries → Jellyfin / JellyEmu**.
Use the final server URL rather than a redirect to another origin. ROMarr uses
Jellyfin's modern MediaBrowser Authorization header, so Jellyfin 12 does not
need legacy authorization enabled.
Set `LIBRARY_KIND=jellyemu` with `LIBRARY_URL` and `LIBRARY_API_KEY` for
environment configuration. Legacy `ROMM_*` credentials are for RomM, not
Jellyfin. A `LIBRARY_*` authenticator requires a valid `LIBRARY_URL`; a legacy
`ROMM_*` authenticator requires a valid `ROMM_URL`. If an existing setup mixes
the two naming families for one RomM server, move the credentials to match the
URL's family or set both URLs explicitly to the same scheme, host, and port.
A missing or invalid URL does not transfer credentials to the other family.

ROMarr keeps masked saved credentials when editing a library at the
same scheme, host, and port. If you change that origin or the backend type,
enter credentials for the new server before saving or testing it. Separate
browser aliases do not inherit credentials, and the portal does not follow
redirects to a different origin. For sign-in through an external identity
provider, open the configured library directly in your browser. Renaming a
profile keeps its existing portal session; changing its target, backend or
credentials, or removing the profile, discards cached portal cookies.

Set the optional library ID to limit discovery to one Jellyfin library. The
library path in ROMarr and the Jellyfin library must point to the same files,
even when the paths inside their containers differ.

JellyEmu registers ROMs, including folder-based sets, as Jellyfin items of type
**Book** with the **JellyEmu** tag. ROMarr filters on both and does not include
ordinary books or videos even when they share the same library. A Play link
opens JellyEmu's player; it does not transfer a Jellyfin user session or sync
saves. JellyEmu's optional direct RomM integration is configured separately
inside Jellyfin.

For a read-only deployment check, use each server's configured URL (including
any base path):

| Service | GET endpoint | What it proves |
| --- | --- | --- |
| RomM | `/api/heartbeat` | Server responds and reports its version |
| RomM, read-only bearer token | `/api/platforms`; `/api/roms?limit=1&order_by=id&with_char_index=false&with_filter_values=false` | Client can read platforms and one bounded page |
| Jellyfin | `/System/Info/Public` | Jellyfin responds and reports its version |
| Jellyfin, existing API key | `/Plugins`; `/Items?Recursive=true&IncludeItemTypes=Book&Tags=JellyEmu&Fields=Tags&Limit=1` | JellyEmu plugin status and catalog visibility; add `ParentId` for a targeted library |
| JellyEmu | `/jellyemu/systems` | Plugin controller answers independently of Jellyfin's core API |

The published ROMarr RomM contract workflow exercises real RomM deployments.
The JellyEmu connector tests use an isolated Jellyfin-shaped HTTP fixture,
not a running Jellyfin server. None of these read-only checks triggers an
import, a library refresh, playback, or a save sync.
