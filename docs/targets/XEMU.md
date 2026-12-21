# xemu

Copies original Xbox games into a `games` folder, sends the MCPX boot ROM and the flash ROM, and sets xemu's games folder in `xemu.toml` so the games show in xemu's game list.

xemu is by the [xemu project](https://xemu.app/) and its contributors. This plugin is written for ROMarr from xemu's settings; no code is copied.

## What it sends

- Xbox games (`.iso` images in xemu's format) to `games/`.
- The MCPX boot ROM, `mcpx_1.0.bin`, and the flash ROM, `Complex_4627.bin` (also found as `Complex_4627v1.03.bin`), to `bios/` when ROMarr has them. xemu needs both, and a hard disk image, to start a game.
- `xemu.toml` with `games_dir` in `[general]` set to the `games` folder. With **Use the sent ROMs** on, `bootrom_path` and `flashrom_path` in `[sys.files]` point at the files in `bios/` too. An existing `xemu.toml` keeps all its other settings, and the original is kept once as `xemu.toml.romarr-backup`.

The hard disk image is not sent: xemu's own setup makes one.

## Set it up

1. Use the folder that holds `xemu.toml` as the **destination**:
   - Windows: `%APPDATA%\xemu\xemu`, or the folder with `xemu.exe` if an `xemu.toml` is already there.
   - Linux: `~/.local/share/xemu/xemu`.
   - macOS: `~/Library/Application Support/xemu/xemu`.
2. If xemu sees that folder under another path, set **Path on the device** so the paths in `xemu.toml` are right.
3. Turn on **Use the sent ROMs** only after a send has put both ROMs in `bios/`. Until then, xemu keeps the ROM paths you set in its own settings.
4. Send while xemu is closed, then start it: the games show in its game list.

## What was checked

Where xemu keeps `xemu.toml`, the `games_dir`, `bootrom_path` and `flashrom_path` keys and their sections were checked against xemu's source. The written file was checked as TOML by Python's own TOML reader. It has not been run in xemu.
