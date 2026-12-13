# Send to devices

**Send to devices** puts games from your ROMarr library onto an emulator, a frontend, an FPGA console, a flash cart or a handheld, laid out the way that device expects. Each device is its own **built-in plugin**, off until you switch it on, and every plugin works the same way: pick a destination, preview, send.

The plugins are listed in [docs/targets](targets/README.md), one guide each.

## Why built-in plugins

ROM Hub plugins run in a sandbox with no filesystem and no LAN, and these plugins must write to an SD card, a mounted share or an emulator's own folder. So they ship inside ROMarr, like [Handheld Sync](HANDHELD-SYNC.md), use nothing but Python's standard library, and run wherever ROMarr runs: Windows, macOS, Linux, Docker and the Android app.

## Use it

1. Open **Hub → Send to devices**, find your device and switch its plugin on.
2. Set the **destination**: the folder ROMarr writes into. That is usually the mounted SD card, USB drive or share for a device, or the emulator's data folder on this machine. In Docker, mount it into the container first.
3. Set the **path on the device** if the device sees that folder under another name (a MiSTer sees its SD card as `/media/fat`, a handheld as `/roms`). Settings files that name paths use it.
4. Choose a **platform** (or all), what to include (games, BIOS, saves, settings files) and the plugin's own options.
5. **Preview** lists every file, what will be skipped and why, and which BIOS files are missing. **Send** does it in the background; **Stop** halts it between files.
6. **Download settings files** gives a ZIP of the generated files and the BIOS, with a list of where every game goes, for a device you can't mount.

## What a send will and won't do

- It **never deletes** anything on the device.
- A file that is already there and the same is left alone, so a second send writes nothing. A different file at the same path is **kept**, unless you tick **Replace files that differ**.
- **Saves are never replaced**, even with that box ticked: the copy on the device may be newer.
- Settings files the device already has are **merged** (only the keys ROMarr sets change) and the original is kept once as `<name>.romarr-backup`. A file ROMarr can't read is left alone.
- Every path is checked: nothing can be written outside the destination, through `..` or a symlink on the device. The destination can't be a system folder, ROMarr's data folder or inside your library.
- **Hardlink instead of copy** saves space when the destination is on the same disk as the library; when it isn't, ROMarr copies.
- Cue sheets, GDI files and `.m3u` playlists bring their tracks and discs with them.
- BIOS files come from the BIOS folders ROMarr already knows. A file with a known MD5 that doesn't match is reported, not sent.

## For plugin authors

A plugin is one module in `romarr/targets/plugins/` that defines `TARGET`, an instance of a `Target` subclass from `romarr/targets/base.py`, and is listed in `MODULES` in that package's `__init__.py` (an explicit list, so the Android build loads them without scanning the disk). It describes:

- `folders`: ROMarr platform slug → folder on the device.
- `game_path()`, `save_path()`, `bios()`: where things go, as relative POSIX paths.
- `files()`: the settings files to generate (playlists, gamelists, INI keys), each optionally with a `merge` function that updates an existing file.
- `options`: what the operator can choose, and `verified`: an honest line on what was checked against documentation and what was tried on real hardware.

The engine (`romarr/targets/engine.py`) does the copying, merging, checking and confinement, so a plugin never touches the filesystem. `tests/test_send_to_targets.py` holds every plugin to the same contract; each plugin also has `tests/targets/test_<slug>.py` and a guide in `docs/targets/`.

The API is `GET /api/v1/targets`, `POST /api/v1/targets/save`, `/plan`, `/send`, `/bundle` and `/job/cancel`, and `GET /api/v1/targets/job`, all in the OpenAPI document.
