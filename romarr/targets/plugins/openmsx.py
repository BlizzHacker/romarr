"""openMSX: MSX software and system ROMs into openMSX's own file pools.

openMSX keeps a user folder, ``share`` under ``~/.openMSX`` on Linux and
macOS and under ``Documents\\openMSX`` on Windows. It finds system ROMs
anywhere below ``share/systemroms`` by their SHA-1, so their file names do
not matter, and its other default file pool, ``share/software``, holds ROMs,
disks and tapes. Both pools are on by default, so no settings file changes.

Only one file may be in each zip of a system ROM, so ROMarr copies system
ROMs as they are and does not repack them.
"""

from __future__ import annotations

from ..base import BiosFile, Context, Target, join, safe_component

#: System ROM dumps under the names emulators commonly keep them. openMSX
#: matches by checksum, so these are only the names ROMarr looks for.
SYSTEM_ROMS = (
    ("msx", "MSX.ROM", "MSX1 BIOS and BASIC"),
    ("msx2", "MSX2.ROM", "MSX2 BIOS and BASIC"),
    ("msx2", "MSX2EXT.ROM", "MSX2 sub-ROM"),
    ("msx2", "MSX2P.ROM", "MSX2+ BIOS and BASIC"),
    ("msx2", "MSX2PEXT.ROM", "MSX2+ sub-ROM"),
    ("msx", "DISK.ROM", "Disk drive ROM"),
    ("msx2", "DISK.ROM", "Disk drive ROM"),
    ("msx", "FMPAC.ROM", "FM-PAC music cartridge ROM"),
    ("msx2", "FMPAC.ROM", "FM-PAC music cartridge ROM"),
    ("msx", "KANJI.ROM", "Kanji font ROM"),
    ("msx2", "KANJI.ROM", "Kanji font ROM"),
)


class OpenMSX(Target):
    slug = "openmsx"
    name = "openMSX"
    kind = "emulator"
    summary = ("Copies MSX and MSX2 games into openMSX's software folder and system ROMs "
               "into its systemroms folder, where openMSX finds them by checksum.")
    credit = "openMSX is by the openMSX team (openmsx.org)."
    upstream_url = "https://openmsx.org/"
    device_os = ("windows", "macos", "linux")
    sends = ("games", "bios")
    verified = ("The user share folder on each system and the default share/systemroms "
                "and share/software file pools checked against openMSX's setup guide "
                "and its filepool command reference. Not run in openMSX.")
    folders = {"msx": "msx", "msx2": "msx2"}

    def game_path(self, row: dict, ctx: Context) -> str | None:
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        return join("share", "software", folder, safe_component(row.get("filename") or ""))

    def bios(self, ctx: Context) -> list[BiosFile]:
        return [BiosFile(platform, name, join("share", "systemroms", name), required=False,
                         note=f"{note}. openMSX uses its built-in C-BIOS without it.")
                for platform, name, note in SYSTEM_ROMS]


TARGET = OpenMSX()
