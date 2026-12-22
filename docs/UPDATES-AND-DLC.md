# Base games, updates and DLC

Games on consoles with online updates and add-ons come as several packages:
the base game, an update (patch) and DLC. Indexers carry each one as its own
upload, plus combined packs such as `Game + Update 1.05 + 3 DLC`. ROMarr
tells them apart when it searches, and files them the way RomM reads
multi-file games when it imports.

This applies to PlayStation 3, PlayStation 4, PlayStation 5, PSP, PS Vita,
Nintendo 3DS, Wii U, Switch, Switch 2, Xbox 360 and PC. Retro and cartridge
systems have no updates or DLC, and there "patch" means a ROM hack, so their
rules are unchanged.

## Search

ROMarr reads which parts a release title holds. It shows the result on the
Search page (`base game`, `update`, `DLC`, or a mix such as
`base game + update + DLC`) and in the scoring reasons.

- Update words: `Update`, `Patch`, `Hotfix` and `Title Update`, plus package
  names such as `A0105-V0100` and `CUSA12345-patch`.
- DLC words: `DLC`, `Add-On`, `Season Pass` and `CUSA12345-ac`.
- A word joined to the game by `+`, `&`, `and`, `with` or `incl` means the
  pack includes that part. The same word standing on its own, as in
  `Game Update 1.05`, means the release is only that part.

How requests use this:

- A request for the game never takes a lone update or DLC, and prefers a pack
  that also holds the update and DLC.
- On the Request page, these platforms show checkboxes for **Base game**,
  **Update** and **DLC**. Asking for all three prefers the pack that covers
  the most. The game is still required first. Whatever the import did not
  bring goes back on Wanted as a request for just those parts. What arrived is
  read from the imported files, not from the release title.
- Ask for **Update** or **DLC** without the base game when you already have
  it. Releases that include the base game again rank lower.
- The API takes the same choice as `parts`, a list of `base`, `update` and
  `dlc`, on `POST /api/request` and `POST /api/v1/wanted/add`.
- A console grab needs evidence that the release is for that console: the
  platform name, its file extension, a title ID, its indexer category or a
  ROM Hub source. Package words alone never make a release usable. PC keeps
  its own category rules, because PC releases rarely name their platform.

## Updates you already have

A request for the update without the game asks for something newer than what
is here. This applies to Switch, Switch 2, PlayStation 4, PlayStation 5,
PS Vita, 3DS, Wii U and Xbox 360, where an update holds everything the ones
before it did. PS3 updates and PC patches often have to be installed one after
the other, so there nothing is refused for being older.

**In a search**, an update that is certainly no newer than the one in the
library is refused, and so is one that names another title ID than the game
you have. The Search page shows the reason when the game is on Wanted for its
update. When several versions of the same update are on offer, the newest
takes the place of the best one, even with fewer seeders. "The same" means
the same name, regions, title ID, parts and protocol, and from your preferred
group or not. The score decides everything else, so a pack that covers more of
what you asked for, or the group you prefer, still wins.

**After a download**, its packages are judged by what they are rather than by
the release's name. A loose Switch NSP or NSZ and a PS4 PKG are read; other
formats go by their file name, and one that says too little goes on as before:
a PS5, Vita or 3DS package without a title ID in its name goes to review.
A download that holds only an update or DLC is not imported when it brings
nothing: its update is not newer, it is for another title ID (usually another
region's edition), or the same file is already filed. What happens then:

- Failed download handling blocklists the release with that reason and looks
  for another. The entry stays: remove it under **Blocklist** if you want that
  release after all, for example after deleting the update it was compared
  with.
- With that handling off, or when the download also holds files ROMarr does
  not know or a newer version under a file name already in use, it waits in
  Queue for you. While it waits, the game is not searched for. Turning failed
  download handling back on reaches rows that already wait after a restart.
- When another download already answered the request, the row just ends.
- A complete torrent stays in its client while **Keep completed downloads for
  seeding after import** is on.

Rows that were already waiting for review when ROMarr is updated are settled
the same way. A release you pick by hand on the Search page is never dropped,
so that is the way to install an older update on purpose. A PS4 backport is
not judged by its version either.

### Which versions are compared

| Written as | Where | Compared with |
|---|---|---|
| `[v131072]`, `[131072]`, `v131072` | Switch; `[v1040]` on 3DS and Wii U | the same kind of number |
| `v1.0.2`, `4.04c`, `v01.05`, `A0105-V0100` | release titles and file names; PS4 packages | other dotted versions |
| `Title Update 5`, `TU5` | Xbox 360 | other title updates |

Versions of different kinds say nothing about each other, and nor do numbers
that sort differently as decimals and as counters (`1.9` and `1.10`, `1.09`
and `1.1`). ROMarr treats those as unknown, never as older. A title states a
version only when every number in it is accounted for: with a range
(`v1.0.2-v1.0.5`), a hotfix or build number, a firmware version, a date or a
file size in it, it states none.

A Switch release is usually named after the version the game shows
(`Update v1.0.2`), and its file after the one the console counts
(`v131072`). Nothing public links the two. So an old Switch update whose title
gives only the first kind is found out after its download, once for each
uploader's copy; the Wanted backoff applies from the third in a row.

The library's version comes from the file name or, for Switch and PS4
packages, from the package. A game is found by its name or one of its
additional titles, in the library its platform is filed into. A game file with
the update merged into it is not counted as having that update.

## Import

RomM files a multi-file game as one folder and reads each file's category
from the first folder inside it. ROMarr imports these platforms into RomM
libraries the same way. Other library types (Folder, RetroBat, Gaseous,
Retrom, Gameyfin) keep their flat layout, because frontends such as RetroBat
expect one file per game in each system folder.

```text
<library>/<platform>/<Title>/<base game>
<library>/<platform>/<Title>/update/<update>
<library>/<platform>/<Title>/dlc/<dlc>
```

`<Title>` is the requested game's name. When a library folder already holds
the base game of the same title, that folder is used instead, so a later
update or DLC joins its game. Whether a package is the base, an update or DLC
comes from the best evidence each platform offers:

| Platform | What identifies a package |
|---|---|
| PS4 | The package header: content type, plus the patch flags for updates. The application version comes from its `param.sfo`. |
| Switch, Switch 2 | The 16-digit title ID: base, update (`…800`) or DLC. An NSP or NSZ on disk states it in its file table (the ticket's name, or a `.cnmt.xml`); otherwise it is the bracketed one in the name. |
| 3DS | The title ID's high word: `00040000` base, `0004000E` update, `0004008C` DLC. |
| Wii U | The title ID's high word: `00050000` base, `0005000E` update, `0005000C` DLC. |
| PS3, PS5, PSP, Vita | The serial or content ID (`BLUS30443`, `PCSE00120`) says which game; folder and file names say what it is. |
| Xbox 360, PC | Folder and file names. |

Downloads whose packages a PS4 header identifies import without review, and
so do Switch, Switch 2 and 3DS packages whose title IDs all belong to one
game. A Switch package whose name states another title ID or part than its
contents goes to review. So does an update or DLC whose name states no title ID when it
would land loose in the platform folder: under a scene name, nobody could tell
later what it is. A download whose file is already in the library waits in
Queue too, instead of being fetched again.

Everything else follows the existing review rules in Queue. The roles you
choose there decide the folders, and Queue shows the resulting destination
tree for you to confirm before anything is written. A file name never decides
on its own. Packages naming different title IDs go to review, so an update
for another game never joins this one.

Outside RomM's Switch routing, Queue confirms a download only with a base game
in it. An update waiting there has to be removed from Queue and filed by hand.

Some release groups add `.hdf` to a Switch package (`game.nsp.hdf`). It is an
ordinary NSP, and is imported as `game.nsp`.

Some downloads keep the flat layout:

- a download holding more than one base game;
- a game folder reached through a link;
- an install set of many files, such as a PC repack or a Wii U folder dump.
  These keep their existing one-folder layout.

Switch libraries on RomM keep their reviewed bundle routing, which already
uses `update/` and `dlc/` (see [Switch inventory](SWITCH-INVENTORY.md)).

Turn the layout off under **Settings → Media Management → In RomM libraries,
file games with updates and DLC as one game folder** (`game_package_folders`,
on by default).
Files already in your library are never moved.

## Keep only the newest updates

Each update lands beside the ones before it, so a game's `update/` folder
grows with every patch. Set **Settings → Media Management → Keep only the
newest N updates of each game** (`keep_update_versions`) to remove older
updates when a newer one is imported. `0`, the default, keeps them all.

Only what can be proved is removed. The file must be an update (by its
header, title ID, `update/` folder or name), its version must be readable
from its name (`[v131072]`, `A0105-V0100`, `v1.05`) or, when the name leaves
out the version or title ID, from inside a Switch or PS4 package, and it must
have the same title ID as the newer ones and count versions the same way. Here
`1.10` counts as newer than `1.9`. A file that states no title ID is only
compared inside a game's `update/` folder. A file with no readable version, a
link, a version that ties with a kept one and the file just imported are never
removed. Each removal is written to History.
