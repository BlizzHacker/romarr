# Hatari

Copies Atari ST disk images into a `disks` folder, sends a TOS image, and sets Hatari's floppy folder in `hatari.cfg` so the disks are there when you open the floppy selector.

Hatari is by the [Hatari team](https://hatari.tuxfamily.org/). This plugin is written for ROMarr from Hatari's manual and settings; no code is copied.

## What it sends

- Atari ST disk images (`.st`, `.msa`, `.stx` and the like) to `disks/`.
- A TOS image, `tos.img`, to `tos/tos.img` when ROMarr has one. Hatari comes with EmuTOS, so a missing TOS is not an error.
- `hatari.cfg` with `szDiskImageDirectory` in `[Floppy]` set to the `disks` folder. With **Use the sent TOS image** on, `szTosImageFileName` in `[ROM]` points at `tos/tos.img` too. An existing `hatari.cfg` keeps all its other settings, and the original is kept once as `hatari.cfg.romarr-backup`.

## Set it up

1. Use Hatari's home folder as the **destination**:
   - Linux: `~/.config/hatari`.
   - macOS: `~/Library/Application Support/Hatari`.
   - Windows: `C:\Users\<you>\AppData\Local\Hatari`.
2. If Hatari sees that folder under another path, set **Path on the device** so the paths in `hatari.cfg` are right.
3. Turn on **Use the sent TOS image** only after a send has put `tos/tos.img` there. A TOS path to a missing file stops Hatari from starting.
4. Send, then start Hatari and open the floppy selector: the disks are in the folder it opens.

## What was checked

The home folder on each system, the `szDiskImageDirectory` and `szTosImageFileName` keys, their sections and the `name = value` format were checked against Hatari's source and manual page. It has not been run in Hatari.
