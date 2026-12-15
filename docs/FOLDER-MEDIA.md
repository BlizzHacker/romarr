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
   **Discover**, it keeps what the catalogue already said (title, cover,
   year, genres), so its import costs no lookup at all. Typed in by hand,
   the title you typed is looked up once at import. Games no DAT covers,
   such as Xbox 360 Games on Demand and XBLA folders, are identified this way.
3. **Anything else** (a manual import, a game already on disk) is looked up
   by its file or folder name. When that misses, up to two second guesses
   follow: without a trailing edition tag (`Resident Evil Zero HD
   Remaster` → `Resident Evil Zero`), then the scene name read as words
   (`Rabbids.Invasion.XBOX360-COMPLEX` → `Rabbids Invasion`,
   `complex-rabbids.invasion.iso` → `rabbids invasion`).

What a game was identified as also names it on the Library page, whatever
its file is called: `complex-rabbids.invasion.iso` is listed as **Rabbids
Invasion**. The file itself is not renamed (use the library rename tool for
that), and a library server such as RomM keeps its own names. It also fills
the year and genres, so the decade and genre filters include folder-library
games. Both appear after the next library refresh.

## Games that are folders

A multi-disc set, an Xbox 360 Games on Demand or XBLA package and an
extracted `default.xex` game are each a folder. Their media and gamelist
entry are named after that folder, in the system's own `images` folder and
`gamelist.xml` (`./images/Halo 3-thumb.png`, `<path>./Halo 3/default.xex</path>`),
never after the launch file inside, which would give every XEX game the same
`default` picture.

## Games already in the library

On **Settings → Libraries**, press **Scrape media** on the library's row.
The preview reads the disk only and spends no provider quota: it lists the
games with no cover (or no screenshot or marquee, when those are on).
**Scrape** then fetches them in the background:

- one game at a time, with a pause between lookups;
- at most 200 games per run (`limit` on the API, up to 2,000);
- a game identified at import, by hash, costs no lookup at all;
- the run stops as soon as ScreenScraper says the daily quota is spent.
  Run it again tomorrow and it carries on with what is still missing.

## What is never touched

- A media file that already exists for a game, in any image format, is kept.
  Files are created with an exclusive create, so a race cannot overwrite one.
- A gamelist field that already has a value is kept. A merge only adds games
  and fills empty fields; nothing is removed. The file is replaced atomically.
- A `gamelist.xml` that declares a DOCTYPE or ENTITY is refused, not parsed.
- A rewritten `gamelist.xml` keeps its old permissions; a new one gets the
  usual permissions for a new file, so a frontend running as another user
  can read it.

## Export

**Export ES-DE / RetroPie gamelist.xml** now includes the
description, release date, developer and genre of every game a provider has
identified.

## API

`POST /api/v1/library/scrape` with `{"library": "<id>"}` previews;
add `"apply": true` to start a run. `GET /api/v1/library/scrape/status`
reports its progress.
