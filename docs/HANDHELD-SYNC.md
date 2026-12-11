# Handheld Sync

**Handheld Sync** puts your RomM library on a handheld. It builds a folder laid out for one handheld OS from what RomM holds, then pushes that folder to the device over SFTP. It also has tools for curating RomM collections and audits that find gaps and duplicates in the catalogue.

The workflow (curate, project, deploy) comes from [RetroBridge](https://github.com/gerpy/retrobridge) by Tokumeino. RetroBridge is GPL-3.0 and ROMarr is MIT, so Handheld Sync contains none of RetroBridge's code or data: it is written for ROMarr from RetroBridge's documented behaviour. If you want RetroBridge itself, it runs as its own container next to RomM.

## Turn it on

Handheld Sync is a **built-in plugin**: it ships with ROMarr and is off until you switch it on. ROM Hub plugins run in a sandbox that cannot touch your library or your LAN, and this plugin has to do both, so it runs inside ROMarr instead.

1. Open **Hub → Handheld Sync** and choose **Turn on Handheld Sync**.
2. On **Overview**, set the **projections folder**. It must be on the same filesystem as your library, because projections are hardlinks (the default suggestion is a `Projections` folder beside the library). On a drive with no hardlinks at all, such as an exFAT or FAT32 SD card or USB disk on Windows or macOS, or some network shares, ROMarr writes copies instead, and the job and the health check say so because copies use extra space.
3. Run the **health check**. It checks RomM (5.5.2 or newer), folder permissions, that hardlinks will work, the mapping tables, presets, arcade routing, built projections and rclone.

Handheld Sync uses the RomM connection in **Settings**. To point it at another RomM, or to use an API token, fill in the RomM fields on **Overview**. Creating collections needs a token with the `collections.write` scope; everything else only reads.

## Projections: a folder per device

A projection is a folder laid out for one handheld OS. ROMs are **hardlinked**, so a 300 GB projection costs no extra disk space (on a drive without hardlinks they are copied, and a later run copies only what changed). BIOS files are downloaded from RomM's firmware API and checked against the MD5 RomM recorded.

A ROM projection preset chooses:

- **Platforms**: all, only some, or all but some (RomM slugs such as `gba`, `psx`).
- **Collections** (optional, in the JSON box): blocks of "in all of these, in none of those", OR-ed together. With no blocks every ROM from the chosen platforms is kept. `"scope": "catalog"` lets the blocks reach across every platform.
- **Mapping table**: which device folder each platform goes to. Bundled tables cover ES-DE / RetroArch, KNULLI / Batocera, ArkOS / ROCKNIX, OnionOS, Spruce OS, muOS and MinUI / NextUI.
- **Arcade routing**: RomM 5.5+ files arcade romsets by emulator family (`roms/fbneo/cps1/sf2.zip`). Each family or subfolder is a source you can switch off or send to its own folder. When two sources give the same file to one folder, a priority list (or a per-file choice) decides; the dry run lists every clash.
- **Multi-disc games**: one folder per game; one folder per game named `Game.m3u` (for ES-DE); an `.m3u` at the system root with the discs in a hidden `.discs` folder; or flat.
- **Protected packs**: folder groups that are never written to (for example `ports` and Android launcher folders). A preset can switch a pack off.

**Dry run** lists what would be added, replaced and removed. **Apply** does it and writes `<folder>.tsv`, an inventory of the projection, beside it. Handheld Sync only ever replaces or removes files it made itself (it keeps a manifest), so gamelists, scraped art and anything else you put in the folder stay.

A BIOS projection preset uses a BIOS table. In it, `.` is the BIOS folder itself, `-` skips a platform, `slug/file → sub/name` renames one file and `slug/file → -` skips it.

## Deploy: push to the device over SFTP

A deploy preset pushes one projection folder to the device with rclone's SFTP backend. Give the device's **LAN** address and, optionally, a **WAN** address (a Tailscale name, for example), each with its own port and bandwidth limit, and pick which one to use.

- **Test SFTP** lists the device folder, then makes and removes a test folder in it.
- **Dry run** lists exactly what a push would copy and delete.
- A ROM push runs `rclone sync --delete-after`, so nothing is deleted until every copy has landed, and stops if it would delete more files than the preset's limit. A BIOS push only copies and never deletes.
- Three layers of excludes protect what lives only on the device: system clutter (`.DS_Store` and the like), the protected packs, and the preset's own patterns per system with ready-made templates for scraped media, gamelists, saves and playlists. Matching ignores case, and an excluded file is never deleted.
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
