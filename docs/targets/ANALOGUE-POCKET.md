# Analogue Pocket (openFPGA)

Copies games and BIOS files into the Pocket's `Assets` folders, where the openFPGA cores look for them, and battery saves into `Saves`.

The Analogue Pocket and openFPGA are by [Analogue](https://www.analogue.co); the cores are by independent developers. This plugin is written for ROMarr from Analogue's developer documentation and the cores' install guides; no code is copied.

## What it sends

- Games to `Assets/<platform>/common/` for Game Boy (`gb`), Game Boy Color (`gbc`), Game Boy Advance (`gba`), NES and Famicom (`nes`), SNES (`snes`), PC Engine / TurboGrafx-16 (`pce`) and Mega Drive / Genesis (`genesis`). Famicom Disk System games go in a `Famicom Disk System` folder inside `nes`.
- BIOS files: `dmg_bios.bin`, `gbc_bios.bin`, `gba_bios.bin` and the Famicom Disk System BIOS as `fds.bios`.
- Battery saves as `Saves/<platform>/common/<game>.sav`.

Neo Geo and arcade games are not sent: those cores need per-game files from their own installers.

## Set it up

1. Install the openFPGA cores you want on the Pocket's SD card first (an updater tool does this).
2. Put the SD card in this machine and use it as the **destination**. Leave **Path on the device** empty.
3. Send, put the card back, and open the core from **openFPGA** on the Pocket.

## What was checked

The Assets and Saves layout was checked against Analogue's developer documentation, and the platform folder and BIOS names against published openFPGA install guides. It has not been tried on a Pocket.
