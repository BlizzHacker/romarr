# Flycast

Copies Dreamcast games into one folder each, puts the Dreamcast BIOS where Flycast looks for it, and adds the games folder to Flycast's content locations in `emu.cfg`, keeping the folders you already have.

Flycast is by [flyinghead and its contributors](https://github.com/flyinghead/flycast). This plugin is written for ROMarr from Flycast's manual and settings; no code is copied.

## What it sends

- Dreamcast games to `games/<game>/`, so a GDI or CUE keeps its track files beside it. A GDI or CUE disc gets a folder of its own, because every GDI names its tracks `track01.bin` and up. Every disc of a CHD or CDI game shares one folder.
- The Dreamcast BIOS, `dc_boot.bin`, to `data/dc_boot.bin` when ROMarr has it. Flycast boots most games without it, so a missing BIOS is not an error.
- `emu.cfg` with the `games` folder added to `Dreamcast.ContentPath` in its `[config]` section. An existing `emu.cfg` keeps all its other settings and folders, and the original is kept once as `emu.cfg.romarr-backup`.

## Set it up

1. Use Flycast's data folder as the **destination**:
   - Windows: the folder with `flycast.exe`.
   - Linux: `~/.local/share/flycast`.
   - Android: the Flycast folder you chose in the app.
2. If Flycast sees that folder under another path, set **Path on the device** so the content location is right.
3. On Linux, Flycast reads `emu.cfg` from `~/.config/flycast`, not the data folder. Untick **Write emu.cfg** there and add the `games` folder once in Flycast under **Settings > General > Content Location**.
4. Send, then start Flycast: the games appear in its list.

## What was checked

The `data/dc_boot.bin` location was checked against Flycast's manual page. The `Dreamcast.ContentPath` option, its `[config]` section, the semicolon-separated list and its quoting were checked against Flycast's source, and the `name = value` line format against its settings writer. It has not been run in Flycast.
