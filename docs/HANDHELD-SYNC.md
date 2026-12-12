# Handheld Sync

**Handheld Sync** puts your RomM library on a handheld. It builds a folder laid out for one handheld OS from what RomM holds, then pushes that folder to the device over SFTP. It also has tools for curating RomM collections and audits that find gaps and duplicates in the catalogue.

The workflow (curate, project, deploy) comes from [RetroBridge](https://github.com/gerpy/retrobridge) by Tokumeino. RetroBridge is GPL-3.0 and ROMarr is MIT, so Handheld Sync contains none of RetroBridge's code or data: it is written for ROMarr from RetroBridge's documented behaviour. If you want RetroBridge itself, it runs as its own container next to RomM.

## Turn it on

Handheld Sync is a **built-in plugin**: it ships with ROMarr and is off until you switch it on. ROM Hub plugins run in a sandbox that cannot touch your library or your LAN, and this plugin has to do both, so it runs inside ROMarr instead.

1. Open **Hub → Handheld Sync** and choose **Turn on Handheld Sync**.
2. On **Overview**, set the **projections folder**. It must be on the same filesystem as your library, because projections are hardlinks (the default suggestion is a `Projections` folder beside the library). On a drive with no hardlinks at all, such as an exFAT or FAT32 SD card or USB disk on Windows or macOS, or some network shares, ROMarr writes copies instead, and the job and the health check say so because copies use extra space.
3. Run the **health check**. It checks RomM (5.5.2 or newer), folder permissions, that the projections folder and the library are on the same filesystem (by device ID) and, once the projections folder exists, that hardlinks work there (it makes and removes one empty test link inside that folder, never elsewhere), the mapping tables, presets, arcade routing, built projections and rclone.

Handheld Sync uses the RomM connection in **Settings**. To point it at another RomM, or to use an API token, fill in the RomM fields on **Overview**. Creating collections needs a token with the `collections.write` scope; everything else only reads.

## Projections: a folder per device

A projection is a folder laid out for one handheld OS. ROMs are **hardlinked**, so a 300 GB projection costs no extra disk space (on a drive without hardlinks they are copied, and a later run copies only what changed). BIOS files are downloaded from RomM's firmware API and checked against RomM's MD5 when RomM has one; a file RomM has no MD5 for is written unchecked. Signing in to RomM with a username and password works for BIOS downloads; an API token needs the `firmware.read` scope.

A ROM projection preset chooses:

- **Platforms**: all, only some, or all but some (RomM slugs such as `gba`, `psx`).
- **Collections** (optional, in the JSON box): blocks of "in all of these, in none of those", OR-ed together. With no blocks every ROM from the chosen platforms is kept. `"scope": "catalog"` lets the blocks reach across every platform.
- **Mapping table**: which device folder each platform goes to. Bundled tables cover ES-DE / RetroArch, KNULLI / Batocera, ArkOS / ROCKNIX, OnionOS, Spruce OS, muOS and MinUI / NextUI. They follow each OS's documented folder names and have not been checked on every device, so look over a dry run before the first push.
- **Arcade routing**: RomM 5.5+ files arcade romsets by emulator family (`roms/fbneo/cps1/sf2.zip`). Each family or subfolder is a source you can switch off or send to its own folder. When two sources give the same file to one folder, a priority list (or a per-file choice) decides; the dry run lists every clash.
- **Multi-disc games**: one folder per game; one folder per game named `Game.m3u` (for ES-DE); an `.m3u` at the system root with the discs in a hidden `.discs` folder; or flat.
- **Protected packs**: folder groups that are never written to (for example `ports` and Android launcher folders). A preset can switch a pack off.

**Dry run** lists what would be added, replaced and removed. **Apply** does it and writes `<folder>.tsv`, an inventory of the projection, beside it. Handheld Sync only ever replaces or removes files it made itself (it keeps a manifest), so gamelists, scraped art and anything else you put in the folder stay. A damaged manifest stops the apply instead of being treated as empty, and the health check reports it.

While it works, Handheld Sync writes into a `.handheld-tmp` folder inside the projection and moves each finished file into place, so a half-written file never sits under a real name. When an apply finishes with no errors it writes a `.handheld-built` marker; an apply that stops early or hits errors removes it, and a real ROM push refuses to run until the marker is back.

A BIOS projection preset uses a BIOS table. In it, `.` is the BIOS folder itself, `-` skips a platform, `slug/file → sub/name` renames one file and `slug/file → -` skips it.

## Deploy: push to the device over SFTP

A deploy preset pushes one projection folder to the device with rclone's SFTP backend. Give the device's **LAN** address and, optionally, a **WAN** address (a Tailscale name, for example), each with its own port and bandwidth limit, and pick which one to use.

Every deploy preset needs the device's **SSH host key**, as one or more `known_hosts` lines (for example the output of `ssh-keyscan -p 22 192.168.1.50`). rclone refuses a device whose key does not match, so a look-alike on the network cannot collect the password.

- **Test SFTP** lists the device folder, then makes and removes a test folder in it.
- **Dry run** lists exactly what a push would copy and delete.
- A ROM push runs `rclone sync --delete-after`, so nothing is deleted until every copy has landed. The preset's delete limit (200 by default; 0 means the push deletes nothing) is passed to rclone as `--max-delete`: it is a cap that stops deleting once reached, not a check made before the push starts, so run a dry run first when you expect many deletes. A BIOS push only copies and never deletes.
- Three layers of excludes protect what lives only on the device: system clutter (`.DS_Store` and the like), protected folders, and the preset's own patterns. ROM pushes always protect built-in directories such as `saves`, `states`, and `images` at any depth; custom protected packs apply at the destination root. Enable the saves template to also protect loose save files such as `*.srm` and `*.sav` outside these directories. Matching ignores case, and excluded files are neither copied over nor deleted.
- A failed local ROM or BIOS replacement keeps previously projected files instead of pruning them. Successful individual writes remain for the next retry; this is not a whole-directory rollback.
- Reports list at most 500 files to copy and 500 to delete, and 200 errors; when a list is cut the report says so.
- **Copy for BIOS** duplicates a ROM deploy preset as a BIOS one; check its device folder before using it.

The SFTP password is obscured by rclone, stored apart from the presets in a file only ROMarr can read, and handed to rclone through its environment, never on a command line. No API response returns it.

## Collection tools

All tools read the RomM catalogue. A **selection** is a small JSON expression: `{"collection": "Favourites"}`, `{"platform": "gba"}`, or `{"op": "and" | "or" | "not", "of": [...]}`.

- **Export** a selection as a text list (`[platform/subfolder] file | title`) or a four-column TSV.
- **Compare** two selections: A minus B, B minus A, in both, in either.
- **Build a collection** from an expression, preview it, then create it in RomM. A name RomM already uses is refused.
- **Import a list** as a collection: one game per line as `[platform] file | title`, or a TSV with a `platform` column. The check lists every line it could not find and every line that matched more than one game.

Lists can match games two ways. **Strict** means the same RomM entry. **Editorial** means what a person would call the same game: an arcade romset is the same whichever emulator files it, and anything else matches on its file name without region, language and revision tags.

## Audits

Audits are read-only; results appear under **Current job**.

- **Coverage and orphans**: ROMs in no collection, ROMs no projection picks, RomM entries whose files are gone, and files in the library RomM has not indexed.
- **Compare arcade sources**: what each of two sources has, probable renames, files filed under different subfolders, arcade BIOS sets filed as games, and archives with a broken header.
- **Duplicates**: region and revision variants, translations and hacks beside their original, the same arcade set in two subfolders, and the same title on more than one platform.
- **Catalogue hygiene**: PAL-only copies of home console games (they run slow on a 60 Hz handheld), loose disc files, `.m3u` and `.cue` files that point at missing discs, and unidentified entries.

## How it compares with RetroBridge

| RetroBridge | Handheld Sync |
|---|---|
| ROM and BIOS projections, mapping editor, protected folders, SFTP deploy, list tools, collection builder and import, four audits, health audit, single-job lock | Included |
| English, Spanish and French interface | ROMarr's own interface, in 24 languages |
| Rotating log files and a separate container | ROMarr's logs and support bundle; no extra container |
| Command line (`--audit`, `--list`, preset runs) | The HTTP API (`/api/v1/handheld/*`, in the OpenAPI document) |
| Writing a list straight into a local folder from the browser | Lists are shown to copy or save |

The **Devices** tab of **Hub → Library & Devices** still writes commands for you to run on another machine; Handheld Sync does the work from ROMarr.
