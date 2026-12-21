# MAME

Copies arcade and Neo Geo sets into a `roms` folder and adds that folder to MAME's `rompath` in `mame.ini`, keeping every folder you already list there.

MAME is by the [MAME team](https://www.mamedev.org/). This plugin is written for ROMarr from MAME's documented options; no code is copied.

## What it sends

- Arcade and Neo Geo sets to `roms/`, one zip per game, under the names they have in your library.
- The Neo Geo BIOS set, `neogeo.zip`, to `roms/` when you send Neo Geo games.
- `mame.ini` with the `roms` folder added to `rompath`. An existing `mame.ini` keeps all its other settings and folders, and the original is kept once as `mame.ini.romarr-backup`. With no `mame.ini`, ROMarr writes one with only `rompath`, keeping MAME's default `roms` folder first.

Sets must already suit the MAME version you run: ROMarr copies them as they are and does not rebuild or check romsets.

## Set it up

1. Use MAME's folder as the **destination** (the folder with `mame.exe` on Windows, or `/home/<you>/.mame` on Linux and `/Users/<you>/.mame` on macOS; `~/.mame` also works).
2. If MAME sees that folder under another path, set **Path on the device** so `rompath` is right.
3. Untick **Write mame.ini** if you'd rather add the folder to `rompath` yourself.
4. Send, then start MAME: the games appear in its list.

## What was checked

The `rompath` option, its semicolon-separated format and its default were checked against MAME's option table in its source, and the line format against the `mame.ini` MAME writes. It has not been run in MAME.
