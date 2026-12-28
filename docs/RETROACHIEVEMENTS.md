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

Supported: SNES `.sfc` and `.smc` (including a 512-byte copier header), loose
or as the only ROM in a `.zip`; PS1 ISO9660 `.iso`, ordinary track-one `.bin`
and `.cue`/BIN. A zip is read in memory, never extracted, and has no hash when
it holds no ROM or several, or its ROM is encrypted, damaged, or larger than
64 MiB. Remote-only games, CHD, other archives, unusual discs, and other
systems are not checked. This does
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
  `POST /api/v1/manualimport`. The field appears for `.sfc` and `.smc`
  files and SNES zips, and a scan row's `retroachievements_hash_check` says whether it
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

**Settings → Media Management** holds your RetroAchievements release criteria.
They decide which supported releases ROMarr offers and in what order:

- **Offer other languages after English ones** (on by default). Turn it off to
  list only releases tagged `En` or from an English-speaking region.
- **Among English releases**, prefer a retail release or a patched one (retail
  by default). A community English patch of a Japanese-only game still comes
  before the Japanese release itself.
- **Include MSU-1, hack and subset releases** (on by default). They are listed
  last in their group.

The list says how many releases your criteria hid. Criteria only choose what is
offered; the hash check before writing still decides.

## Require a supported release for downloads

Two rules apply the same check to finished downloads, just before ROMarr files
each ROM, whether it arrived loose or inside an archive:

- **Refuse SNES downloads that are not a RetroAchievements-supported release
  meeting the criteria** (Media Management, off by default). ROMarr hashes the
  file, looks the hash up in the cached catalogue, and imports it only if it is
  a supported release your criteria allow. It needs the server's key.
- **Required hashes on a Wanted entry.** `POST /api/v1/wanted/required-hashes`
  with `game`, `platform` and `hashes` (up to 64) admits only downloads with
  one of those exact hashes for that request. An empty list clears it. Required
  hashes take precedence over the rule and need no catalogue lookup.

A wrong file is refused and counted as the release's fault, so failed download
handling can replace it while the game stays on Wanted. If ROMarr cannot reach
the catalogue, or the key is missing, the import is refused without blaming the
release, so the download is kept for a retry. A file ROMarr cannot hash, such
as a disc set while only SNES is supported, cannot meet a requirement and is
refused.

A matching RetroAchievements hash satisfies DAT verification. A download for
a request with required hashes is not held to **Refuse cartridge downloads
that do not verify against a loaded DAT**, because the required hash is
checked on every staged ROM and fails closed. That lets a supported patched
release, which No-Intro does not list, import. Manual Import with an expected
hash works the same way once the hash matches, and a DAT "bad dump" verdict
then needs no **Force**. Without required or expected hashes, the DAT rule
applies as before.

## Revision advice

**Health → Revision Upgrades** normally recommends a newer revision by its
name, so it prefers `Rev 1` over the original. With the server's key, the scan
also checks each SNES file ROMarr can hash. A file RetroAchievements supports
is not listed, because changing it would lose its achievements. An unsupported
file whose set ROMarr can find by title is listed with a target: the supported
release your criteria rank first, even when that is an older revision. Among
otherwise equal releases, the one from the owned file's region comes first. One
scan fetches up to 50 release lists, and the catalogue keeps each for a day, so
scanning again covers the rest.

The API does the same with `GET /api/v1/upgrades/revisions?retroachievements=1`.
`GET /api/v1/upgrades/compare` takes `platform` and `game` (a set ID or game page
link) to let support decide between two names. Without them, both endpoints
answer as before.

## Replace a library file with a supported release

`POST /api/v1/wanted/replacement` with `game`, `platform`, `file` and `hashes`
(1 to 64) wants a game again even though it is already in the library, to
replace one of its files. `file` is the absolute path of the file to replace,
inside a library folder: a regular file, not a symlink or a folder. Add
`"search": true` to search at once. Requesting a replacement deletes nothing.

The request carries required hashes, so only a download with one of them is
imported for it. After that import, and before ROMarr asks the library to
rescan, the old file is deleted. History records `replaced`, or `failed` with
the reason if the old file could not be deleted: it was gone, it lies in a
different library from the import, or it is the file just imported. The new
file is kept either way and the request is fulfilled.

A download that fails the check is refused as above and the old file stays in
place. Clearing the entry's required hashes cancels the replacement. Other
imports of the same title, and the reconcile sweep, leave a replacement request
on Wanted, because the file it replaces is in the library by design.

If the hash differs, ROMarr imports or writes nothing and reports the hash it
found. **Import anyway** does not override this check, because it answers a
DAT verdict, not a choice of release. A successful result and its History
entry record the hash. Older ROMarr versions ignore the field, so an API
client should confirm `retroachievements_hash` in the response.
