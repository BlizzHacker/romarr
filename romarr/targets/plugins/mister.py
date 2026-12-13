"""MiSTer FPGA: games, BIOS and saves laid out the way MiSTer's cores look.

Every MiSTer core opens its file browser in ``games/<core folder>`` on the
SD card (``/media/fat``) or, when that folder exists there, on a USB drive
(``/media/usb0``). Boot ROMs and BIOS files sit in the same folder under the
names each core's README gives (``boot.rom``, ``boot0.rom``, ``cd_bios.rom``
and so on), and battery saves live in ``saves/<core folder>/<game>.sav`` on
the SD card. Folder names are not case-sensitive on MiSTer.

The folder names and BIOS names here come from the MiSTer documentation's
console and computer core tables, the "Folders and File naming" wiki page and
the cores' own READMEs. CD-based cores want one folder per game (PSX and
TurboGrafx-16 CD say so outright), so those games get one, with every disc of
a multi-disc game in the same folder so the core can swap them.

Arcade cores (``.mra`` files plus MAME zips) are out of scope: they need the
MRA files and the exact romsets each one names, not a folder of zips.
"""

from __future__ import annotations

import posixpath
import re

from ..base import BiosFile, Context, Option, Target, canon, join, safe_component

#: ROMarr slug -> MiSTer games folder. The console names follow the MiSTer
#: docs (Console Cores table) and the cores' READMEs; computer names follow
#: the Computer Cores table. Case does not matter on MiSTer.
FOLDERS: dict[str, str] = {
    # Nintendo
    "nes": "NES", "famicom": "NES", "fds": "NES",
    "snes": "SNES", "sfam": "SNES",
    "gb": "GAMEBOY", "gbc": "GAMEBOY",
    "gba": "GBA",
    "n64": "N64",
    # Sega
    "genesis-slash-megadrive": "MegaDrive",
    "segacd": "MegaCD",
    "sega32": "S32X",
    "sms": "SMS", "gamegear": "SMS", "sg1000": "SMS",
    "saturn": "Saturn",
    # NEC
    "turbografx16--1": "TGFX16", "supergrafx": "TGFX16",
    "turbografx-16-slash-pc-engine-cd": "TGFX16-CD",
    # Sony
    "psx": "PSX",
    # Atari
    "atari2600": "ATARI7800", "atari7800": "ATARI7800",
    "atari5200": "ATARI5200", "lynx": "AtariLynx",
    # SNK
    "neogeoaes": "NeoGeo", "neogeomvs": "NeoGeo", "neo-geo-cd": "NeoGeo-CD",
    # Others
    "wonderswan": "WonderSwan", "wonderswan-color": "WonderSwan",
    "colecovision": "Coleco", "intellivision": "Intellivision",
    "vectrex": "VECTREX", "odyssey-2-slash-videopac-g7000": "ODYSSEY2",
    # Computers
    "c64": "C64", "c128": "C128", "vic-20": "VIC20", "cpet": "PET2001",
    "amiga": "Amiga", "acpc": "Amstrad", "zxs": "Spectrum", "sinclair-zx81": "ZX81",
    "apple2": "Apple-II", "atari8bit": "ATARI800", "atari-st": "AtariST",
    "mac": "MACPLUS", "sharp-x68000": "X68000", "pc-8800-series": "PC8801",
}

#: Cores that read CD images: each game gets its own folder.
CD_PLATFORMS = frozenset({"segacd", "turbografx-16-slash-pc-engine-cd", "psx", "saturn",
                          "neo-geo-cd"})

#: Cartridge systems whose battery save MiSTer keeps as saves/<folder>/<game>.sav.
#: CD systems (memory cards, backup RAM), N64 and the computers are left out:
#: their save files are not one raw .sav per game, or the docs do not say.
SAVE_PLATFORMS = frozenset({
    "nes", "famicom", "fds", "snes", "sfam", "gb", "gbc", "gba",
    "genesis-slash-megadrive", "sega32", "sms", "gamegear", "sg1000",
    "atari7800", "wonderswan", "wonderswan-color",
})

#: Save files from other emulators that are the raw battery save MiSTer uses.
SAVE_SUFFIXES = (".sav", ".srm")

_DISC_TAG = re.compile(r"\s*\((?:disc|disk|cd|gd)\s*[0-9a-z]{1,2}(?:\s*of\s*\d+)?\)",
                       re.IGNORECASE)


def game_folder_name(filename: str) -> str:
    """The per-game folder for a CD game: its name without the disc tag.

    ``Final Fantasy VII (USA) (Disc 2).chd`` -> ``Final Fantasy VII (USA)``,
    so every disc of a game lands in one folder, as the PSX core asks.
    """
    stem = posixpath.basename(str(filename or "")).rsplit(".", 1)[0]
    stem = _DISC_TAG.sub("", stem).strip()
    return safe_component(stem, fallback="game")


class MiSTer(Target):
    slug = "mister"
    name = "MiSTer FPGA"
    kind = "fpga"
    summary = ("Copies games into each MiSTer core's games folder, BIOS files under the "
               "boot ROM names the cores load, and battery saves into saves/, so every "
               "core finds them from its own menu.")
    credit = ("MiSTer is an open-source FPGA project started by Sorgelig, with cores by "
              "many developers (github.com/MiSTer-devel).")
    upstream_url = "https://mister-devel.github.io/MkDocs_MiSTer/"
    device_os = ("device",)
    sends = ("games", "bios", "saves")
    path_style = "posix"
    default_root = "/media/fat"
    verified = ("Folder names, boot ROM names and the saves folder checked against the "
                "MiSTer documentation (Console and Computer core tables, Folders and File "
                "naming, Core Paths) and the READMEs of the NES, SNES, Game Boy, GBA, "
                "MegaDrive, MegaCD, SMS, TurboGrafx16, PSX, Saturn, N64, NeoGeo, "
                "Atari7800, AtariLynx, WonderSwan, ColecoVision and Intellivision cores; "
                "not tried on the device.")
    options = (
        Option("storage", "Card or USB drive", kind="choice", default="sd",
               choices=(("sd", "SD card (/media/fat)"), ("usb", "USB drive (/media/usb0)")),
               help=("Where this destination is on the MiSTer. Saves are only sent to the "
                     "SD card: MiSTer keeps them in saves/ there.")),
        Option("megadrive_folder", "Mega Drive / Genesis core", kind="choice",
               default="MegaDrive",
               choices=(("MegaDrive", "MegaDrive core (games/MegaDrive)"),
                        ("Genesis", "Older Genesis core (games/Genesis)")),
               help="The current MegaDrive core reads games/MegaDrive; the older Genesis "
                    "core reads games/Genesis."),
    )
    folders = dict(FOLDERS)

    # ---------------------------------------------------------------- games
    def folder_for(self, row: dict, ctx: Context) -> str | None:
        folder = super().folder_for(row, ctx)
        if folder == "MegaDrive":
            return ctx.opt("megadrive_folder") or "MegaDrive"
        return folder

    def game_path(self, row: dict, ctx: Context) -> str | None:
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        name = safe_component(row.get("filename") or posixpath.basename(str(row.get("path") or "")))
        if canon(str(row.get("platform") or "")) in CD_PLATFORMS:
            return join("games", folder, game_folder_name(name), name)
        return join("games", folder, name)

    # ----------------------------------------------------------------- BIOS
    def bios(self, ctx: Context) -> list[BiosFile]:
        def at(folder: str, name: str) -> str:
            return join("games", folder, name)

        out = [
            # NES README: boot0.rom = FDS BIOS, in the NES folder.
            BiosFile("fds", "disksys.rom", at("NES", "boot0.rom"),
                     note="Famicom Disk System BIOS; needed for .fds games."),
            # SNES README: bsx_bios.rom in games/SNES for Satellaview.
            BiosFile("snes", "BS-X.bin", at("SNES", "bsx_bios.rom"), required=False,
                     note="Satellaview BIOS; only for BS-X games.",
                     aliases=("bsx_bios.rom", "BS-X BIOS.sfc")),
            # Game Boy docs: boot1.rom = Game Boy Color boot ROM (optional).
            BiosFile("gbc", "gbc_bios.bin", at("GAMEBOY", "boot1.rom"), required=False,
                     note="Game Boy Color boot ROM; the core runs without it.",
                     aliases=("cgb_boot.bin", "gbc_boot.bin")),
            # GBA README: original BIOS as boot.rom; an open-source one is built in.
            BiosFile("gba", "gba_bios.bin", at("GBA", "boot.rom"), required=False,
                     note="Recommended: the built-in open-source BIOS has issues with some games."),
            # MegaCD README: BIOS in the MegaCD folder named boot.rom.
            BiosFile("segacd", "bios_CD_U.bin", at("MegaCD", "boot.rom"),
                     note="Any one region's Mega-CD / Sega CD BIOS.",
                     aliases=("bios_CD_E.bin", "bios_CD_J.bin", "us_scd1_9210.bin",
                              "eu_mcd1_9210.bin", "jp_mcd1_9112.bin")),
            # TurboGrafx16 README: cd_bios.rom in the TGFX16-CD folder.
            BiosFile("turbografx-16-slash-pc-engine-cd", "syscard3.pce",
                     at("TGFX16-CD", "cd_bios.rom"),
                     note="Super CD-ROM System Card 3.0.", aliases=("cd_bios.rom",)),
            # PSX README: boot.rom = US, boot1.rom = JP, boot2.rom = EU.
            BiosFile("psx", "scph5501.bin", at("PSX", "boot.rom"),
                     note="US BIOS.", aliases=("scph1001.bin", "scph7001.bin", "scph-1001.bin")),
            BiosFile("psx", "scph5500.bin", at("PSX", "boot1.rom"), required=False,
                     note="Japanese BIOS, for Japanese discs.", aliases=("scph-5500.bin",)),
            BiosFile("psx", "scph5502.bin", at("PSX", "boot2.rom"), required=False,
                     note="European BIOS, for European discs.",
                     aliases=("scph-5502.bin", "scph7502.bin")),
            # Saturn docs: boot.rom in games/Saturn; a region-free BIOS is best.
            BiosFile("saturn", "mpr-17933.bin", at("Saturn", "boot.rom"),
                     note="Any Saturn BIOS; a region-free one is recommended.",
                     aliases=("sega_101.bin", "saturn_bios.bin")),
            # N64 README: boot.rom NTSC PIF, boot1.rom PAL PIF, boot3-5.rom 64DD IPL.
            BiosFile("n64", "pif.ntsc.rom", at("N64", "boot.rom"),
                     note="NTSC PIF ROM.", aliases=("pifdata.bin",)),
            BiosFile("n64", "pif.pal.rom", at("N64", "boot1.rom"), required=False,
                     note="PAL PIF ROM, for PAL games.", aliases=("pifdatap.bin",)),
            BiosFile("n64", "64DD_IPL.bin", at("N64", "boot3.rom"), required=False,
                     note="Japanese retail 64DD IPL; only for 64DD disks."),
            BiosFile("n64", "64DD_IPL_DEV.bin", at("N64", "boot4.rom"), required=False,
                     note="Development 64DD IPL; only for 64DD disks."),
            BiosFile("n64", "64DD_IPL_US.bin", at("N64", "boot5.rom"), required=False,
                     note="US retail 64DD IPL; only for 64DD disks."),
            # Atari7800 README: optional system BIOS as boot0.rom.
            BiosFile("atari7800", "7800 BIOS (U).rom", at("ATARI7800", "boot0.rom"),
                     required=False, note="Optional; shows the Atari logo before a game.",
                     aliases=("7800 BIOS (E).rom",)),
            # AtariLynx README: the boot ROM (lynxboot.img) named boot.rom.
            BiosFile("lynx", "lynxboot.img", at("AtariLynx", "boot.rom")),
            # WonderSwan README: boot.rom (WonderSwan), boot1.rom (Color).
            BiosFile("wonderswan", "bw.rom", at("WonderSwan", "boot.rom"),
                     note="WonderSwan boot ROM.", aliases=("ws_bios.bin", "wonderswan.rom")),
            BiosFile("wonderswan-color", "color.rom", at("WonderSwan", "boot1.rom"),
                     note="WonderSwan Color boot ROM.",
                     aliases=("wsc_bios.bin", "wonderswancolor.rom")),
            # Intellivision README: boot0..3.rom.
            BiosFile("intellivision", "exec.bin", at("Intellivision", "boot0.rom"),
                     note="Executive ROM."),
            BiosFile("intellivision", "grom.bin", at("Intellivision", "boot1.rom"),
                     note="Graphics ROM."),
            BiosFile("intellivision", "sp0256-012.bin", at("Intellivision", "boot2.rom"),
                     required=False, note="Intellivoice ROM; only for voice games."),
            BiosFile("intellivision", "ecs.bin", at("Intellivision", "boot3.rom"),
                     required=False, note="ECS ROM; only for ECS games."),
        ]
        # NeoGeo README: these files in games/NeoGeo (and the CD ones in NeoGeo-CD).
        for platform, system in (("neogeomvs", "sp-s2.sp1"), ("neogeoaes", "neo-epo.sp1")):
            out += [
                BiosFile(platform, "000-lo.lo", at("NeoGeo", "000-lo.lo")),
                BiosFile(platform, "sfix.sfix", at("NeoGeo", "sfix.sfix")),
                BiosFile(platform, system, at("NeoGeo", system), required=False,
                         note="System BIOS; uni-bios.rom can stand in for it."),
            ]
        out += [
            BiosFile("neogeomvs", "uni-bios.rom", at("NeoGeo", "uni-bios.rom"), required=False,
                     note="UniBios, recommended by the core.",
                     aliases=("uni-bios_4_0.rom", "uni-bios_3_3.rom")),
            BiosFile("neo-geo-cd", "top-sp1.bin", at("NeoGeo-CD", "top-sp1.bin"),
                     required=False, note="Neo Geo CD (top loader) BIOS; one CD BIOS is needed."),
            BiosFile("neo-geo-cd", "neocd.bin", at("NeoGeo-CD", "neocd.bin"),
                     required=False, note="Neo Geo CDZ BIOS; one CD BIOS is needed."),
            BiosFile("neo-geo-cd", "uni-bioscd.rom", at("NeoGeo-CD", "uni-bioscd.rom"),
                     required=False, note="UniBios CD; one CD BIOS is needed."),
        ]
        return out

    # ---------------------------------------------------------------- saves
    def save_path(self, row: dict, game_rel: str, save_name: str, ctx: Context) -> str | None:
        """saves/<core folder>/<game>.sav, on the SD card only."""
        if ctx.opt("storage", "sd") != "sd":
            return None
        if canon(str(row.get("platform") or "")) not in SAVE_PLATFORMS:
            return None
        if not save_name.lower().endswith(SAVE_SUFFIXES):
            return None
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        stem = posixpath.basename(game_rel).rsplit(".", 1)[0]
        return join("saves", folder, safe_component(stem + ".sav"))


TARGET = MiSTer()
