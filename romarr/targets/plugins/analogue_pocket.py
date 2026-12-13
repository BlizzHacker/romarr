"""Analogue Pocket openFPGA: games and BIOS under Assets, saves under Saves.

Analogue's developer documentation puts files that any core for a platform
can use in ``/Assets/<platform>/common/``, and the nonvolatile data cores
write in ``/Saves/<platform>/common/``, mirroring Assets. The platform ids and
BIOS file names here are the ones the openFPGA cores' install guides use
(``gb``, ``gbc``, ``gba``, ``nes``, ``snes``, ``pce``, ``genesis``).

Platforms whose cores need more than a folder of games (the Neo Geo core's
per-game definitions, the arcade cores' installers) are left out.
"""

from __future__ import annotations

import posixpath

from ..base import BiosFile, Context, Target, canon, join, safe_component

#: ROMarr slug -> openFPGA platform id.
FOLDERS: dict[str, str] = {
    "gb": "gb", "gbc": "gbc", "gba": "gba",
    "nes": "nes", "famicom": "nes", "fds": "nes",
    "snes": "snes", "sfam": "snes",
    "turbografx16--1": "pce",
    "genesis-slash-megadrive": "genesis",
}

#: Platforms whose cores keep a battery save as Saves/<platform>/common/<game>.sav.
SAVE_PLATFORMS = frozenset(FOLDERS) - {"fds"}


class AnaloguePocket(Target):
    slug = "analogue-pocket"
    name = "Analogue Pocket (openFPGA)"
    kind = "fpga"
    summary = ("Copies games and BIOS files into the Pocket's Assets folders that the "
               "openFPGA cores read, and battery saves into Saves, so each core lists "
               "your games.")
    credit = ("The Analogue Pocket and openFPGA are by Analogue (analogue.co); the cores "
              "are by independent developers.")
    upstream_url = "https://www.analogue.co/developer/docs/directories-and-sd-folder-structure"
    device_os = ("device",)
    sends = ("games", "bios", "saves")
    path_style = "posix"
    verified = ("Assets and Saves layout checked against Analogue's developer documentation "
                "(Directories and SD Folder Structure); platform ids and BIOS names from "
                "published openFPGA install guides. Not tried on a Pocket.")
    folders = dict(FOLDERS)

    def game_path(self, row: dict, ctx: Context) -> str | None:
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        name = safe_component(row.get("filename") or "")
        if canon(str(row.get("platform") or "")) == "fds":
            return join("Assets", folder, "common", "Famicom Disk System", name)
        return join("Assets", folder, "common", name)

    def bios(self, ctx: Context) -> list[BiosFile]:
        def common(platform: str, name: str) -> str:
            return join("Assets", platform, "common", name)
        return [
            BiosFile("gb", "dmg_bios.bin", common("gb", "dmg_bios.bin"),
                     note="Game Boy boot ROM.", aliases=("dmg_boot.bin", "gb_bios.bin")),
            BiosFile("gbc", "gbc_bios.bin", common("gbc", "gbc_bios.bin"),
                     note="Game Boy Color boot ROM.", aliases=("cgb_boot.bin", "gbc_boot.bin")),
            BiosFile("gba", "gba_bios.bin", common("gba", "gba_bios.bin"),
                     note="Game Boy Advance BIOS."),
            BiosFile("fds", "disksys.rom", common("nes", "fds.bios"),
                     note="Famicom Disk System BIOS, renamed fds.bios; only for .fds games."),
        ]

    def save_path(self, row: dict, game_rel: str, save_name: str, ctx: Context) -> str | None:
        if canon(str(row.get("platform") or "")) not in SAVE_PLATFORMS:
            return None
        if not save_name.lower().endswith((".sav", ".srm")):
            return None
        folder = self.folder_for(row, ctx)
        stem = posixpath.basename(game_rel).rsplit(".", 1)[0]
        return join("Saves", folder, "common", safe_component(stem + ".sav"))


TARGET = AnaloguePocket()
