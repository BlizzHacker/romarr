# Attract-Mode / Attract-Mode Plus

Copies games into one folder per system and writes the two files Attract-Mode needs for each system: an emulator file that says where the games are and what launches them, and a romlist of the games with their titles, years, makers and genres.

Attract-Mode is by Andrew Mickelson; Attract-Mode Plus is its community continuation. This plugin is written for ROMarr from their documentation; no code is copied.

## What it sends

- Games to `roms/<system>/` (system names as ES-DE uses them, such as `snes`, `megadrive`, `psx`).
- `emulators/<system>.cfg`: `executable`, `args`, `rompath`, `romext` and `system`.
- `romlists/<system>.txt`: Attract-Mode's semicolon-separated list with its header line.

It sends no BIOS or saves: those belong to the emulator Attract-Mode launches.

## Set it up

1. Point the **destination** at Attract-Mode's config folder (`~/.attract` on Linux and macOS, the folder with `attract.exe` on Windows), or at a share it can see.
2. Set **Emulator program** and **Emulator arguments** to what you launch games with. The default runs `retroarch "[romfilename]"`; for RetroArch add `-L <core>` per system by editing the emulator file afterwards.
3. If Attract-Mode reads the folder under another path, set **Path on the device** so `rompath` is right.
4. Send, then in Attract-Mode add a display for each system and pick its romlist.

An emulator file or romlist you already have is kept unless you tick **Replace files that differ**.

## What was checked

The romlist columns and emulator keys were checked against Attract-Mode's documentation. It has not been run in Attract-Mode itself.
