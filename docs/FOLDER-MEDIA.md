# Box art and metadata for folder libraries

RomM, Gaseous and Jellyfin scrape their own art. A plain **Folder** or
**RetroBat** library is read by a frontend straight from disk, so ROMarr can
put the art and the metadata where that frontend looks.

## Turn it on

1. Add a metadata provider under **Settings → Metadata**. ScreenScraper is
   the best fit: it identifies a verified ROM by its hash and supplies
   covers, screenshots and wheel logos. IGDB and RAWG name games and supply
   covers; SteamGridDB fills in covers only.
2. Edit the library under **Settings → Libraries** and set **Scrape media**:
   - **ES-DE** saves `downloaded_media/<system>/covers/<rom name>.png` and
     fills `gamelists/<system>/gamelist.xml`. Both folders sit inside the
     library path unless you set **ES-DE media folder** (for example
     `~/ES-DE/downloaded_media`, whose `gamelists` folder is beside it).
   - **EmulationStation, RetroBat or Batocera** saves
     `<system>/images/<rom name>-thumb.png` beside the ROMs and fills
     `<system>/gamelist.xml` with `<thumbnail>`, `<image>` and `<marquee>`.
3. Tick **Also screenshots** or **Also marquees** if you want them. Each is
   another download, and only ScreenScraper has them.

From then on every verified import into that library gets its cover as soon
as the provider has identified it.

## How a game is identified

ROMarr names a game from the strongest key it has, and never from a
release or folder name when it knows better:

1. **A verified dump** is looked up by its hashes.
2. **A game you requested** is named from the request. Added from
   **Discover**, it keeps what the catalogue already said (title, genres)
   and looks up the cover and the year the game came out on that platform. Typed in by hand,
   the title you typed is looked up once at import. Games no DAT covers,
   such as Xbox 360 Games on Demand and XBLA folders, are identified this way.
3. **Anything else** (a manual import, a game already on disk) is looked up
   by its file or folder name. When that misses, up to two second guesses
   follow: without a trailing edition tag (`Resident Evil Zero HD
   Remaster` → `Resident Evil Zero`), then the scene name read as words
   (`Rabbids.Invasion.XBOX360-COMPLEX` → `Rabbids Invasion`,
   `complex-rabbids.invasion.iso` → `rabbids invasion`).

After the next complete scan, ROMarr can show a provider's identified title on
a folder-library tile and its game detail page. The original name still keys
status, ratings, notes, preferred versions and existing links. Discover and Add Wanted also recognize a local game's identified title to
avoid duplicate requests. This does not change title links or ownership grouping. ROMarr also fills
missing dates, year and genres where appropriate without renaming files or
replacing a library server's own game name. Background cover lookups and imports save their results
without replacing the shelf mid-scan; the next normal scan picks them up.

A multi-disc game is one tile. Files that differ only by a disc tag in
parentheses or brackets (`Game (Disc 1).iso` and `Game (Disc 2).iso`; also
`[Disc 2]`, `(Disk 2)`, `(CD 2)` and `(Disc 2 of 3)`) in the same folder,
library and format show once, under the first disc, with a disc count. A bare
`Game Disc 2.iso` has no tag ROMarr recognises, so it stays its own tile, and
so do games from a library server such as RomM, whose folders ROMarr cannot see. The game page
lists every disc and opens each one. Each disc stays its own file and row
underneath, so nothing is renamed or merged on disk. The Library's "Showing"
line says how many disc files are listed under their games. Two files with the
same disc number, such as two dumps of disc 1, stay separate tiles. So does a
later disc that has its own status, rating, notes, default version or tags, so
nothing you wrote on it is hidden.
Use the Library refresh action if you want to start that scan now.

## Games that are folders

A multi-disc set, an Xbox 360 Games on Demand or XBLA package and an
extracted `default.xex` game are each a folder. Their media and gamelist
entry are named after that folder, never after the launch file inside. With
EmulationStation, RetroBat or Batocera that is `./images/Halo 3-thumb.png`
and `<path>./Halo 3/default.xex</path>` in the system's own `gamelist.xml`;
ES-DE keeps its own locations described above. Naming by the launch file
would give every XEX game the same `default` picture.

Bare XBLA names without a standard Xbox 360 directory layout require a
readable game-package header. ROMarr can read those headers from loose
files and ZIPs. Unpack an ambiguous bare package from 7z or RAR before
importing it; named content-type and GoD data layouts retain their
existing rules.

## Games already in the library

On **Settings → Libraries**, press **Scrape media** on the library's row.
The preview reads the disk only and spends no provider quota: it lists the
games with no cover (or no screenshot or marquee, when those are on), and
games whose gamelist entry lacks a name, date, genre or description that
ROMarr already knows (identified after their art was saved). **Scrape** then
fetches them in the background:

- one game at a time, with a pause between lookups;
- at most 200 games per run (`limit` on the API, up to 2,000);
- a game identified at import, by hash, costs no lookup at all;
- a game that only needs gamelist fields costs no lookup either: they come
  from what ROMarr already stored;
- the run stops as soon as ScreenScraper says the daily quota is spent.
  Run it again tomorrow and it carries on with what is still missing.

## Covers on the Library page

Folder and RetroBat games show their box art on ROMarr's own **Library**
page too. ROMarr looks for it on disk, in this order, and fetches nothing
to do so:

1. what the platform folder's `gamelist.xml` points the game at
   (`<thumbnail>`, then `<boxart>`, then `<image>`), so art saved by Skraper
   or another scraper under its own file names is found;
2. `<system>/images/<rom name>-thumb.*` beside the ROMs;
3. `downloaded_media/<system>/covers/<rom name>.*` (or under **ES-DE media
   folder** when that is set).

A game folder (`psx/Some Game/Some Game.cue`) is matched by its folder name
as well as its launch file. Folder listings are cached briefly, so art that a
scrape or another tool saves shows on the Library page within about ten
seconds. When nothing is on disk, the cover a provider
gave when the game was identified (at import, by **Scrape media**, or by an
earlier lookup) is used instead.

When there is neither, ROMarr asks your metadata provider (IGDB, for
example) in the background, by title and platform. A trailing platform
name such as ` - Xbox 360` is dropped before searching. The Library page
does not wait: the cover appears the next time the page loads.

- one game at a time, with a pause between lookups, and at most 500 waiting;
- a cover found is saved in ROMarr's state file, so a restart does not ask
  again. A "no cover" answer is saved too, and retried after 14 days, or
  straight away when the name ROMarr would search for changes (a renamed
  file, or better title cleaning in a newer ROMarr);
- nothing is written into your ROM folders. To save art where a frontend
  reads it, run **Scrape media**.

Art is served only from inside the library path or its media folder, only
as PNG, JPEG, GIF or WebP no larger than 10 MB, and only by a key that names
a game ROMarr already lists. Artwork entries in `gamelist.xml` must be relative to the folder holding
the list. Absolute paths and parent-directory references are ignored.

## What is never touched

- A media file that already exists for a game, in any image format, is kept.
  Files are created with an exclusive create, so a race cannot overwrite one.
- A gamelist field that already has a value is kept. A merge only adds games
  and fills empty fields; nothing is removed. The file is replaced atomically.
- A `gamelist.xml` that declares a DOCTYPE or ENTITY is refused, not parsed.
- A rewritten `gamelist.xml` keeps its existing permissions. A new file
  follows the process's file-creation mask when it can be read safely; otherwise
  it starts owner-only. Grant the frontend account access explicitly if needed.

## Export

**Export ES-DE / RetroPie gamelist.xml** now includes the
description, release date, developer and genre of every game a provider has
identified.

## API

`POST /api/v1/library/scrape` with `{"library": "<id>"}` previews;
add `"apply": true` to start a run. `GET /api/v1/library/scrape/status`
reports its progress. `GET /api/v1/library/cover?key=<key>` serves a
folder game's cover; use the returned `cover` URL from
`GET /api/v1/game` directly. If you need the opaque key for a local cover,
extract its `key` query parameter; the full URL is not a key.
