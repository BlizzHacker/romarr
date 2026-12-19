# MiSTer FPGA

Copies games into the folder each MiSTer core opens, BIOS files under the boot ROM names the cores load, and battery saves into `saves/`, so every core finds them from its own menu.

MiSTer is an open-source FPGA project started by Sorgelig, with cores by many developers ([MiSTer-devel](https://github.com/MiSTer-devel)). This plugin is written for ROMarr from the MiSTer documentation and the cores' READMEs; no code is copied.

## What it sends

- Games to `games/<core folder>/`, using the folder names the cores expect (`NES`, `SNES`, `GAMEBOY`, `GBA`, `MegaDrive`, `MegaCD`, `TGFX16`, `TGFX16-CD`, `PSX`, `Saturn`, `N64`, `NeoGeo` and the computer cores).
- CD games (PSX, Saturn, Mega CD, TurboGrafx-16 CD, Neo Geo CD) get a folder of their own. Every disc of a CHD or ISO game shares one folder, whether the disc is tagged `(Disc 2)` or `- Disc 2`. A cue sheet game keeps one folder per disc, because each disc's tracks are often named the same, and each cue brings its own tracks.
- Neo Geo sets go to `games/NeoGeo/`. The core loads the sets that its `romsets.xml` lists: the file it ships with is for Darksoft sets, and MAME sets need decrypted ROMs and a `romsets.xml` of your own. ROMarr copies the sets as they are.
- BIOS files renamed to what each core loads, for example the US PlayStation BIOS as `games/PSX/boot.rom` and the PC Engine System Card as `games/TGFX16-CD/cd_bios.rom`.
- Battery saves from cartridge systems as `saves/<core folder>/<game>.sav` (SD card only).

Arcade games are not sent: MiSTer's arcade cores need `.mra` files and the exact romsets each one names.

## Set it up

1. Put the MiSTer's SD card (or the USB drive it uses for games) in this machine, or mount it over the network, and use that as the **destination**.
2. Leave **Path on the device** empty; this plugin writes no file that names a path.
3. Choose **SD card** or **USB drive** under **Card or USB drive**. Saves are only sent to the SD card, because MiSTer keeps them there.
4. If you still use the older Genesis core, choose it under **Mega Drive / Genesis core**.
5. Send, then put the card back and pick a game from the core's menu.

## What was checked

Folder names, boot ROM names and the saves folder were checked against the MiSTer documentation (the console and computer core tables, Folders and File naming, Core Paths) and the READMEs of the main console cores. It has not been tried on a MiSTer.
