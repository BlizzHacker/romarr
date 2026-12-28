# RetroAchievements checks for local media

Set `ROMARR_RETROACHIEVEMENTS_API_KEY` in the ROMarr **server** environment to
your RetroAchievements **Web API Key**, then restart ROMarr. Don't enter it in
the browser or expose it in a shared Compose file. For Compose, pass the key
from a private `.env` file through the optional environment entry. For a native
or LXC install, set it in the service's environment.

Open a local SNES or PlayStation game and select **Check RetroAchievements**.
ROMarr reads the exact local game once per check, compares its platform-specific
hash with the official game catalogue, and shows a link to the supported
achievement set when that exact dump matches. Similar names and artwork do not
count as evidence. ROMarr sends your key and console number to the fixed
RetroAchievements HTTPS API but sends **neither your ROMs nor their hashes**.
Console catalogues are cached in memory for a day; API errors are not treated
as missing achievements. No online credential is needed to browse Games.

Supported: SNES `.sfc` and `.smc` (including a 512-byte copier header); PS1
ISO9660 `.iso`, ordinary track-one `.bin` and `.cue`/BIN. Remote-only games,
CHD, archives, unusual discs, and other systems are not checked. This does
not yet scan the whole library, filter Games, or affect collection selection.

Synthetic SNES, ISO, and raw CUE/BIN fixtures were compared with
[rcheevos 1376722](https://github.com/RetroAchievements/rcheevos/tree/1376722fa59c223a7e7e79edc978e1c5fb6f74aa).
The [official catalogue API](https://api-docs.retroachievements.org/v1/get-game-list)
provides only the set of recognized hashes; it is not used as a ROM source.

## Require a supported release

Each game's **Supported Game Files** page on RetroAchievements lists the
exact hashes that work with its achievement set. To make sure a new SNES file
is one of them, give ROMarr the hash you expect. This check runs locally,
needs no API key, and sends nothing to RetroAchievements.

- **Patched variants:** enter it under **Expected RetroAchievements hash** or
  send `expected_retroachievements_hash` to `POST /api/v1/game/patch`. See
  [ROM patches](ROM-PATCHES.md).
- **Manual Import:** after a scan, enter it in the optional
  **RetroAchievements hash** field beside **Import**, or send
  `expected_retroachievements_hash` with the path and platform to
  `POST /api/v1/manualimport`. The field appears for loose `.sfc` and `.smc`
  files, and a scan row's `retroachievements_hash_check` says whether it
  applies. ROMarr hashes the file after any scanner staging, just before filing.

With the key set, **Choose from RetroAchievements** (on the game page) or
**Choose** (on a Manual Import row) lists the set's supported releases by
name and fills in the hash you pick. ROMarr finds the set from the exact
current file when it can, otherwise from a title match on the name, and
otherwise asks for the game's RetroAchievements page link or ID. Releases
tagged `En` come first, then releases from English-speaking regions, then the
rest; a region alone does not prove the language. A release's patch link, when
RetroAchievements has one, is shown beside it. ROMarr sends only the set ID and
your key and caches each list for a day. Picking a release only fills in the
field: the check below still decides.

On the game page, **Download and apply this patch** fetches the chosen
release's patch from RetroAchievements' patch repository on GitHub, then applies
it as a patched variant. ROMarr follows links only inside
`github.com/RetroAchievements/RAPatches`, limits the download to 32 MiB, and
keeps it in memory. From a zip it tries each IPS, BPS or UPS file and saves
only the output whose hash is the chosen release. If none matches, it writes
nothing and reports the original's hash. Manual Import imports files as they
are, so a release made with a patch matches only a file that is already
patched there.
`GET /api/v1/retroachievements/releases` takes `platform` and either `game` (a
link or ID) or `name` (for title suggestions).

If the hash differs, ROMarr imports or writes nothing and reports the hash it
found. **Import anyway** does not override this check, because it answers a
DAT verdict, not a choice of release. A successful result and its History
entry record the hash. Older ROMarr versions ignore the field, so an API
client should confirm `retroachievements_hash` in the response.
