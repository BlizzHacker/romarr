# RetroAchievements checks for local media

Set `ROMARR_RETROACHIEVEMENTS_API_KEY` in the ROMarr **server** environment to
your RetroAchievements **Web API Key**, then restart ROMarr. Don't enter it in
the browser or expose it in a shared Compose file. For Compose, pass the key
from a private `.env` file through the optional environment entry. For a native
or LXC install, set it in the service's environment.

## RetroAchievements compatibility

One switch in **Settings → Media Management**, **RetroAchievements
compatibility** (`retroachievements_compatibility`, off by default), keeps
your cartridge and disc games on releases RetroAchievements supports:

- **Downloads.** A finished download on a platform ROMarr can hash
  is imported only if it is a supported release your preferences allow. See
  [Require a supported release for downloads](#require-a-supported-release-for-downloads).
- **Repairs.** **Wanted → Repairs** appears, listing the library files
  RetroAchievements does not support, each with a one-click repair. See
  [Repairs](#repairs).
- **Revision advice.** **Health → Revision Upgrades** never advises a
  supported release away. See [Revision advice](#revision-advice).

**Release Preferences**, under the switch, rank and filter the supported
releases wherever ROMarr lists them. The import rule from earlier versions,
`import_require_retroachievements`, is part of the switch: an install that had
it on starts with the switch on, and setting either through the API sets both.
The game page's **Check RetroAchievements** and an expected hash on Manual
Import or a patch work without the switch, as below.

Open a local game on a platform listed below and select **Check RetroAchievements**.
ROMarr reads the exact local game once per check, compares its platform-specific
hash with the official game catalogue, and shows a link to the supported
achievement set when that exact dump matches. Similar names and artwork do not
count as evidence. ROMarr sends your key and console number to the fixed
RetroAchievements HTTPS API but sends **neither your ROMs nor their hashes**.
Console catalogues are cached in memory for a day; API errors are not treated
as missing achievements. No online credential is needed to browse Games.

Supported cartridges, loose or as the only ROM in a `.zip`, hashed as
RetroAchievements' rcheevos does:

| Platform | Files | Hash |
| --- | --- | --- |
| SNES | `.sfc`, `.smc` | the ROM, after a 512-byte copier header if present |
| NES | `.nes` | the ROM, after a 16-byte iNES header if present |
| Game Boy, Game Boy Color | `.gb`, `.gbc` | the whole file |
| Game Boy Advance | `.gba` | the whole file |
| Master System | `.sms` | the whole file |
| Game Gear | `.gg` | the whole file |
| Genesis / Mega Drive | `.md`, `.gen`, `.bin` (not interleaved `.smd`) | the whole file |

And discs, hashed as rcheevos hashes them:

| Platform | Images | Hashed |
|---|---|---|
| PlayStation | `.chd`, ISO9660 `.iso`, ordinary track-one `.bin`, `.cue`/BIN | the boot executable's name and bytes |
| Dreamcast | `.chd` only | IP.BIN's first 256 bytes, then the boot file it names |
| Sega CD | `.chd`, `.iso`, track-one `.bin`, `.cue`/BIN | the first 512 bytes of the disc, its volume and ROM headers |
| TurboGrafx-CD / PC Engine CD | `.chd` only | the boot header's title, then the boot program it points to |
| PlayStation 2 | CD or DVD `.chd`, `.iso`, track-one `.bin`, `.cue`/BIN | the `BOOT2` executable's name and bytes |
| PSP | DVD `.chd`, `.iso` (not `.cso`) | `PSP_GAME/PARAM.SFO`, then `PSP_GAME/SYSDIR/EBOOT.BIN` |
| GameCube | `.rvz`, full `.iso` or `.gcm` (not NKit, `.gcz` or `.wia`) | the disc and apploader headers, then main.dol's segments |

A CHD is read without chdman: ROMarr decodes only the hunks holding the
sectors it needs (CHD version 5, as `chdman createcd` writes it, with the
`cdlz`, `cdzl`, `cdzs` and `cdfl` codecs; `cdzs` needs Python 3.14; or as
`chdman createdvd` writes it, with `zlib`, `lzma`, `huff`, `flac` and `zstd`, which
also needs Python 3.14)
and, in a compressed CHD, checks its map's CRC and the CRC of each hunk it reads.
A CHD with a parent or another codec has no hash, nor has a compressed one
whose map or a hunk the hash reads is damaged. An uncompressed CHD's map and
hunks carry no CRC, so damage there is not necessarily noticed. Only the
hunks the hash needs are read, so a hash does not show the rest of the disc
is intact. An RVZ is read without dolphin-tool, the same way: ROMarr
decodes only the groups it needs (GameCube discs, compressed with Zstandard,
LZMA, LZMA2 or bzip2, or stored; Zstandard needs Python 3.14) and rebuilds the
padding RVZ keeps as a seed. RVZ keeps no checksum of its data, so a damaged
group that still decompresses gives a hash that matches nothing. A Wii disc
or a WIA file has no hash, and an NKit image, whose padding was removed,
hashes to nothing RetroAchievements knows. A Dreamcast cue/bin or GDI download, or a TurboGrafx-CD cue/bin
download, cannot be checked yet, so a repair refuses it rather than file it
unchecked. A TurboGrafx-CD CHD whose data track has a pregap
the image does not store, or a GameExpress disc, has no hash, since RAHasher
gives it none. RomM's platform name `turbografx-cd` is read as TurboGrafx-CD,
and its games are filed in RomM's `turbografx-cd` folder. Famicom Disk
System `.fds` files are not hashed. RomM's platform name `genesis` is read as Genesis / Mega Drive. A zip is read in memory, never extracted, and has no hash when
it holds no ROM or several, or its ROM is encrypted, damaged, or larger than
64 MiB. A multi-disc game in a folder of its own is checked disc by disc, for
Repairs (below). Remote-only games, zipped discs, other disc
platforms, other archives, and other systems are not checked. Patches apply
to cartridges only. This does
not yet scan the whole library, filter Games, or affect collection selection.

Synthetic SNES, ISO, and raw CUE/BIN fixtures were compared with
[rcheevos 1376722](https://github.com/RetroAchievements/rcheevos/tree/1376722fa59c223a7e7e79edc978e1c5fb6f74aa).
The [official catalogue API](https://api-docs.retroachievements.org/v1/get-game-list)
provides only the set of recognized hashes; it is not used as a ROM source.

## Require a supported release

Each game's **Supported Game Files** page on RetroAchievements lists the
exact hashes that work with its achievement set. To make sure a new cartridge file
is one of them, give ROMarr the hash you expect. This check runs locally,
needs no API key, and sends nothing to RetroAchievements.

- **Patched variants:** enter it under **Expected RetroAchievements hash** or
  send `expected_retroachievements_hash` to `POST /api/v1/game/patch`. See
  [ROM patches](ROM-PATCHES.md).
- **Manual Import:** after a scan, enter it in the optional
  **RetroAchievements hash** field beside **Import**, or send
  `expected_retroachievements_hash` with the path and platform to
  `POST /api/v1/manualimport`. The field appears for the SNES and Game Boy
  Advance files and zips ROMarr can hash, and a scan row's `retroachievements_hash_check` says whether it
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

On the game page, **Download and Apply This Patch** fetches the chosen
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

- **RetroAchievements compatibility** (Media Management, off by default). ROMarr hashes the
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
as several discs in one download, cannot meet a requirement and is refused; a
multi-disc repair takes its discs one download at a time (see Repairs). A single
PlayStation, PlayStation 2 or Sega CD disc is checked as a CHD or ISO, or as
a cue with its tracks; a PSP disc as a CHD or ISO; a Dreamcast or
TurboGrafx-CD disc as a CHD.

A matching RetroAchievements hash satisfies DAT verification. A download for
a request with required hashes is not held to **Refuse cartridge downloads
that do not verify against a loaded DAT**, because the required hash is
checked on every staged ROM and fails closed. That lets a supported patched
release, which No-Intro does not list, import. Manual Import with an expected
hash works the same way once the hash matches, and a DAT "bad dump" verdict
then needs no **Force**. Without required or expected hashes, the DAT rule
applies as before.

## Repairs

With **RetroAchievements compatibility** on, **Wanted → Repairs** lists, case by case, the library files RetroAchievements
does not support, each with the supported releases that would replace it,
ranked by your criteria. Cases come from two places:

- **ROMarr's own check.** Each file ROMarr can hash, a cartridge loose or zipped or a
  single PlayStation disc, is
  looked up. An unsupported file whose set the title names becomes a case. A
  multi-disc game, which RomM lists as one row named after its folder, is read
  through the folder's `.m3u` (or, without one, its `(Disc 1)` to `(Disc N)`
  files, a cue sheet and the `.bin` tracks it names counting as one disc) and every disc is hashed; it is a case when any disc is unsupported,
  and the page lists each disc with whether it is supported. One
  visit fetches up to 50 release lists; the rest follow on later visits.
  File hashes are cached by path, size, and modification time, in memory and in
  `cache/retroachievements-hashes.json` beside ROMarr's data, so after a restart
  only new or changed files are read again. Console catalogues and release lists
  are kept for their day in `cache/retroachievements/` as well. They are public
  RetroAchievements data, and the key is never written.
- **A RAChecker handoff.** Import a version 1 handoff JSON (up to 4 MiB) on
  the page, or `POST /api/v1/repairs/handoff`. Its files are matched to the
  library by RetroAchievements hash, so RAChecker's paths do not matter. It is
  kept in `repairs-handoff.json` beside ROMarr's data until you forget it.

A case is **Open**, **Requested** (a replacement is on Wanted), **A supported
copy is already in the library** (beside the old file, perhaps in another
language), **Confirmed** (the old file is gone and a supported copy is in, of any release
RetroAchievements supports for the game, not only those the case lists; a multi-disc
game only by a whole supported set), or
**Not in this library**. Every state with the old file present offers the
actions. The page shows a case's state as **Open**, **In Progress**, **Needs
Attention**, **Retrying**, **Supported Copy Present**, or **Repaired**, beside
the cover the library has for the file. Chips above the list filter it by
those statuses, with a count on each that follows the repairs as they move;
the choice is kept while ROMarr stays open. Repairs act only on the library each platform's
imports go to, and a case's state is judged there. When the same file is also
in another library, that copy is listed on the case but never repaired, even
after the target library's copy is gone.

**The steps.** Each case ends with the five steps of a repair: **Request**,
**Find**, **Download**, **Verify** (**Patch and Verify** for a patched
release), and **Replace**. Each is coloured by its status: green when done,
blue while running, red where the repair stopped, amber when it needs a look
(a retry under way, or a supported copy beside the file), dashed when the
route did not need it (patching a file already in the library downloads
nothing). Selecting a step shows what happened, in plain words, when it
happened, what to do next if it stopped, and the History text it came from.
The step that stopped or is running is selected when the page opens. The steps
are read from the case's History (`progress` on each case from
`GET /api/v1/repairs`), from the newest Wanted request on: a failure belongs to
the step its text names (no usable release to Find, a damaged download to
Download, a wrong hash or a patch that does not fit to Verify, an old file
kept to Replace), and a later download starts the steps after Find again. A
request the server refuses, which History never sees, shows on the Request
step. The rest of the case's History is under **History**.

**Repair With This Release** approves the replacement with the selected
release, and picks the route itself (`POST /api/v1/repairs/repair` with the
case's `key` and the release's `hash`):

- **An unpatched release** is requested with its hash required and its name
  tried first, and searched for now.
- **A patched release whose clean base is in a folder library** is built
  there: ROMarr fetches the patch RetroAchievements lists and applies it.
- **A patched release with no base in reach** is requested with its hash
  required and its clean bases allowed, and searched for by the bases' names.
  When a download with a base's hash arrives, ROMarr fetches the listed patch,
  applies it before anything is published, and files only an output with the
  release's exact hash, under the release's name. The base itself is not
  filed. A patch that cannot be fetched keeps the download for a retry; a base
  no listed patch fits is refused as the release's fault.
- **Where the clean base comes from.** The base is the release
  RetroAchievements or the RAChecker handoff names. When neither names one,
  as for a translation that is the set's only supported release, a loaded
  No-Intro DAT can: `Tomato Adventure (Japan) (En) (v1.1.1) (Translator)` is
  patched from `Tomato Adventure (Japan)`. The longest run of the name's
  leading tags that is exactly an entry in any loaded DAT for the platform is
  taken, with its MD5 as the base's hash; for cartridges a No-Intro ROM's MD5
  is its RetroAchievements hash. For NES and SNES that holds only without a
  header (iNES, or a 512-byte copier header), so a headered entry is not used. DATs still
  loading are not waited for: their bases appear once they are loaded. The base and the patched output are both still
  checked by hash, so a DAT entry that is not the patch's base only means no
  download fits. When a cartridge repair fails because no base is known and
  no DAT is loaded for the platform, the message says so and suggests adding
  the platform's No-Intro DAT (or, while DATs are still loading, waiting for
  them). With a DAT for the platform loaded, or a base named some other way,
  it says nothing about DATs.
- **The patch's own record of its base comes first.** BPS and UPS patches
  record the size and CRC32 of the ROM they are made for. When neither
  RetroAchievements nor the handoff names a base, **Repair With This Release**
  fetches the patch first. If the case's own file is that ROM, it is patched.
  If a loaded DAT has that ROM, it is the base to download, whatever the
  release's name suggests. If neither has it, the repair stops before
  anything is downloaded and names the CRC32. An IPS patch records nothing,
  so its base is still taken from the name. A downloaded base with the right
  hash that no patch fits is blocked by that hash, so a later request that
  wants the same base (another release made from it) lifts the block.
- **A disc keeps the library's format.** When the file being replaced is a
  CHD, the search tries releases that say they are CHDs first (`[CHD]`,
  `(CHD)`, or a `.chd` file in the name or in the file a torrent names), at
  each step: the releases the repair names, then the others. A release that
  says nothing about its format is tried after them. When the release
  arrives as a cue sheet with its tracks, or as an ISO, it is
  checked by hash, then converted to CHD where it was staged, before anything
  is published: a cue sheet to a CD CHD, an ISO to a DVD CHD when the file it
  replaces is one or the image is too large for a CD, otherwise to a CD CHD.
  The conversion runs on your
  [Compressatorium](CONVERSION.md) (chdman's `createcd` or `createdvd`),
  through the same run the Conversion page uses: the CHD is restored and must
  match the download byte for byte, and its manifest is kept with the
  Conversion page's runs. The CHD is then hashed again and filed alone, under
  the release's name. Without Compressatorium, or when chdman is unavailable
  or the conversion fails, the download is filed as delivered (a cue/bin set
  in its own folder). A PSP ISO is filed as delivered for now: the Conversion
  page's format table records PPSSPP as reading CSO, not CHD. A GameCube
  disc replacing an RVZ keeps RVZ the same way: releases that say they are
  RVZs (`[RVZ]`, `.rvz`) are tried first, and an ISO is converted to RVZ by
  Compressatorium's dolphin-tool (`dolphin_rvz`), restored, compared byte for
  byte, and hashed again before it is filed; a `.gcm` is filed as delivered,
  since dolphin-tool there takes an `.iso`. Either way
  History records a `convert` event saying which, and the case's **Verify**
  step shows it. Compressatorium must see the library at the paths ROMarr
  uses and be able to write in ROMarr's staging folders (run it as ROMarr's
  user). A cue/bin replacing a cue/bin, and every download that is not a
  repair, keep the format they arrive in.
- **A multi-disc game is replaced by a whole set.** Its candidates are the
  game's complete supported sets: every release named `<title> (Disc n)`,
  numbered 1 to N without a gap, one hash per disc, such as `Shenmue
  (Europe) (En,Fr,De,Es)` Discs 1 to 3. A bonus disc without a number
  (`Shenmue Passport`) is not part of one, and one disc of several never
  replaces one disc (a multi-disc GameCube or PSP game is not repaired as a
  set yet: the discs are held as CHDs, which GameCube has no hash for and
  PPSSPP is not recorded as reading). The request requires every disc's hash and searches for
  the discs by name, one at a time. Each download that has one of them is
  held in `held-discs/` beside ROMarr's data, outside the library, so RomM
  and your frontends never see part of a set; History records a `held`
  event and the **Verify** step counts the discs held. A held disc is not
  searched for again, and a copy of it elsewhere in the library does not
  stop it being held. A disc that arrives as a cue sheet is converted to CHD
  first, as above, whatever format the old folder holds; a disc ROMarr
  cannot hold as one CHD is refused, and its download fails. One that has its
  hash but could not be converted (no Compressatorium, or a failed
  conversion) is not blamed on its release: the set waits until **Repair With
  This Release** is chosen again. Dropping the request, clearing its hashes
  or asking for an ordinary replacement deletes the discs it held. Integrations
  are told the game is available only once the set is filed, at its own
  paths. Choosing the same set again keeps its held discs, even if the old
  folder was moved; choosing another set clears them. When the last disc is held, the set is filed
  as one new folder beside the old one, named after the set, with its discs
  and an `.m3u` listing them: the discs are copied into a staging folder,
  every disc is hashed again there, and the folder is renamed into place.
  Then the old folder is deleted with everything in it, its playlist and
  any OnionOS `.m3u.onion.bak` included, but only while it still holds the
  discs it held when the set was chosen (by name, size and modification
  time, a cue sheet's tracks included; a different or changed folder at its
  path is kept, with the held discs, until the set is chosen again), and RomM's entry for it is cleaned
  up as for a file. A folder holding a subfolder or a link is kept. Until
  the last disc arrives the library is unchanged. If the set cannot be
  filed (a folder with its name is in the way, say), the old folder stays,
  the discs stay held, the request stops searching, and **Repair With This
  Release** files the held discs once the cause is fixed, without
  downloading them again. A set named exactly like the old folder is filed
  beside it as `<name> (replacement)` and takes the name once the old
  folder is gone. If ROMarr stops partway, the next attempt (**Repair With
  This Release**, or the request's next search) recognises a set already
  filed by its discs' hashes and finishes, never filing it twice (a
  frontend's own file beside it, such as `.m3u.onion.bak`, does not stop
  that); any other folder of that name is still never filed over. A set's
  folder name is kept within 200 UTF-8 bytes, so a long title in a wide
  script still fits the file system's limit. While a set is being
  filed, choosing a set for the same game again, changing its required
  hashes, asking for an ordinary replacement or dropping the request is
  refused (409) until it finishes, and work begun for an earlier request
  never changes a newer one or its held discs. A request that changes
  anyway while its set is copied keeps the old folder beside the new set.
  A held disc whose copy no longer has its hash where it is filed is held
  no more, and **Repair With This Release** downloads it again. Filed discs
  and the playlist are created like the library's other files (mode 0666
  less the umask), so RomM and players running as another user read them.
- **A patched release with no base known at all**, such as a fix patch made
  for the very release you have, is built from the case's own file. So is
  one whose base is the case's own file. ROMarr
  reads its ROM (loose, or the only ROM in its zip), applies the listed patch,
  and imports the output through Manual Import with the release's hash
  expected and the old file to replace. A file the patch does not fit changes
  nothing.

**Remove the Unsupported Copy** appears when a release RetroAchievements
supports is already in the same library as the case's file (the case shows
**A supported copy is already in the library**). After you confirm, it deletes
only the case's own file, through the same checks as a replacement: never the
supported copy, never outside the library, never through a symlink. RomM's
entry for it is cleaned up as after a repair, and a replacement request that
still points at the file ends (`POST /api/v1/repairs/remove-copy`).

Removing a blocklist entry for a release refused for its RetroAchievements
hash recovers nothing: the download is not imported, and the game is not put
back on Wanted, since it is a known wrong release for the repair that fetched
it.

**Import the Staged File** imports a file already on the server through
Manual Import, with the release's hash expected.

Each deletes the old file only after the new one has the exact hash, then asks
the library to rescan. `POST /api/v1/manualimport` and `POST /api/v1/game/patch`
take the same `replaces` field (an absolute path inside a library folder), and
it needs the expected hash. `POST /api/v1/wanted/replacement` takes the
release names to try first (`names`) and the clean bases (`base_hashes`).

A replacement's search never takes a release named like the file it replaces,
such as `Alien 3 (USA) (Rev 1).zip` for that same file: it could only be
refused as already in the library. Releases named like the wanted release, or
its clean base, are tried before the others. Names are compared without their
suffix, case, punctuation, or a bracketed platform tag, so `Alien.3.USA` matches
`Alien 3 (USA).sfc` and `Alien 3 (USA) (SNES)` is the same release.
Releases are tried first when they name the wanted one in either No-Intro's
convention or the older GoodTools one: `Final Fantasy Tactics Advance (E) (M5)`
for `(Europe) (En,Fr,De,Es,It)`, `(U) [!]` for `(USA)`, `(UE)` for `(USA,
Europe)`. Revisions, other tags, and flags such as `[b1]` or `[T+Ger]` must still
agree; a GoodTools language count such as `(M6)` is not compared, since GoodTools
counted languages its own way. When no result names the wanted release, a plain
one is tried before one with extra bracketed tags, such as a sound-restoration
hack.
A named release's own title also counts as the game's, so `Dragon Quest VI -
Maboroshi no Daichi (Japan)` is found for **Dragon Quest VI**; it still meets
the same title rules, and the hash check decides what is imported.
A search that finds nothing usable says how many results were the file being
replaced, and how many are on the blocklist.
A download the import refuses as already in the library, by name or by content
(such as `(USA, Australia)` for the same dump as `(USA)`), is blocklisted for a
replacement, so its next search does not fetch the same file again.

A download refused only for its hash, because the request wanted another one,
is blocklisted with that hash (`refused_hash`). When a later replacement for
the same game wants that hash, as a required release or a clean base, the block
is lifted, and the `wanted` event in History says so. Other blocks stay.

**RomM keeps a replaced file's entry**, marked missing from the filesystem,
and the new file becomes a new entry. With a RomM token that may write ROMs
(`roms.write`), ROMarr removes that old entry from RomM's database once RomM
itself reports the file missing: right after the replacement if RomM already
does, otherwise on a later library refresh, after RomM's rescan. An entry RomM
cannot be asked about yet is tried again on later refreshes. It never deletes a file
this way (`delete_from_fs` is always empty). An entry with saves, states,
screenshots, notes, or collections attached is kept, and History says what it
holds (`cleaned`). Until it is removed, ROMarr hides such an entry, so the game
is not listed twice. ROMarr remembers the files it retires (`retired_files` in its settings),
and also reads `replaced` events in History.

## Revision advice

**Health → Revision Upgrades** normally recommends a newer revision by its
name, so it prefers `Rev 1` over the original. With **RetroAchievements
compatibility** on and the server's key, the scan also checks each cartridge
file and PlayStation disc ROMarr can hash. A file RetroAchievements supports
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
