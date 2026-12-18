# openMSX

Copies MSX and MSX2 games into openMSX's `software` folder and MSX system ROMs into its `systemroms` folder. openMSX looks in both folders by default, so no settings change.

openMSX is by the [openMSX team](https://openmsx.org/). This plugin is written for ROMarr from openMSX's setup guide; no code is copied.

## What it sends

- MSX and MSX2 games (ROMs, disks and tapes) to `share/software/msx/` and `share/software/msx2/`.
- System ROMs, when ROMarr has them, to `share/systemroms/`: `MSX.ROM`, `MSX2.ROM`, `MSX2EXT.ROM`, `MSX2P.ROM`, `MSX2PEXT.ROM`, `DISK.ROM`, `FMPAC.ROM` and `KANJI.ROM`. openMSX finds system ROMs by checksum, so their names don't matter to it. Without them, openMSX starts its free C-BIOS machines.

## Set it up

1. Use openMSX's user folder as the **destination**, the folder that holds `share`:
   - Linux and macOS: `~/.openMSX`.
   - Windows: `C:\Users\<you>\Documents\openMSX`, or `C:\Users\<you>\OneDrive\Documents\openMSX` if OneDrive backs up your Documents.
2. If you set `OPENMSX_HOME`, use that folder instead.
3. Send, then open a game in openMSX from `share/software`. Under **Machine > Test MSX hardware**, openMSX shows which machines found their system ROMs.

## What was checked

The user folder on each system and the default `share/systemroms` and `share/software` file pools were checked against openMSX's setup guide and its `filepool` command reference. It has not been run in openMSX.
