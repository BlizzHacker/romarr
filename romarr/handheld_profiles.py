"""Folder layouts of the handheld operating systems Handheld Sync projects for.

Every handheld OS reads ROMs from a folder per system, and each one names
those folders its own way: ES-DE wants ``megadrive``, OnionOS wants ``MD``,
MinUI wants ``Sega Genesis (MD)`` (the tag in brackets picks the emulator).
A projection is only useful if the folder names match exactly, so the layouts
are data an operator can read and correct, not logic.

Layouts are keyed by RomM platform slug, the name RomM gives a platform in its
API (``genesis``, ``tg16``, ``fbneo``). Arcade platforms can also be keyed by a
subfolder: ``fbneo/cps1`` routes RomM 5.5+'s ``roms/fbneo/cps1/`` romsets to
their own folder on the device. A ROM table row is ``slug<TAB>folder``. A BIOS
table row is ``slug<TAB>subfolder`` where ``.`` is the BIOS folder itself and
``-`` skips the platform; ``slug/file<TAB>sub/newname`` renames one file and
``slug/file<TAB>-`` skips it.

The bundled tables are written for ROMarr from each OS's documented folder
names. They are seeded once into ``<data>/handheld/mappings/`` and a seeded
manifest records which ones were offered, so an operator's edits and deletions
survive upgrades; "Restore default" puts one bundled table back on request.

Protected folders are the other half: top-level folders on a device that are
not RomM's (ES-DE's ``ports``, Android launcher folders). A projection never
writes, replaces or prunes them, and a root SFTP push excludes them.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import tempfile
import threading
from pathlib import Path

#: Profiles in the order the UI lists them: id -> label.
PROFILES: dict[str, str] = {
    "esde": "ES-DE / RetroArch",
    "batocera": "KNULLI / Batocera",
    "rocknix": "ArkOS / ROCKNIX",
    "onion": "OnionOS",
    "spruce": "Spruce OS",
    "muos": "muOS",
    "minui": "MinUI / NextUI",
}

#: ES-DE's system folders, which RetroArch-based layouts also follow. The
#: other profiles are written as changes to this one.
_ESDE = {
    "nes": "nes", "famicom": "famicom", "fds": "fds", "snes": "snes", "sfam": "sfc",
    "satellaview": "satellaview", "sufami-turbo": "sufami", "n64": "n64", "64dd": "n64dd",
    "gb": "gb", "gbc": "gbc", "gba": "gba", "nds": "nds", "3ds": "n3ds",
    "virtualboy": "virtualboy", "pokemon-mini": "pokemini", "g-and-w": "gameandwatch",
    "ngc": "gc", "wii": "wii", "wiiu": "wiiu", "switch": "switch",
    "genesis": "megadrive", "sms": "mastersystem", "gamegear": "gamegear", "sg1000": "sg-1000",
    "segacd": "segacd", "sega32": "sega32x", "saturn": "saturn", "dc": "dreamcast",
    "naomi": "naomi", "atomiswave": "atomiswave",
    "psx": "psx", "ps2": "ps2", "ps3": "ps3", "psp": "psp", "psvita": "psvita",
    "tg16": "pcengine", "turbografx-cd": "pcenginecd", "supergrafx": "supergrafx", "pc-fx": "pcfx",
    "neogeoaes": "neogeo", "neogeomvs": "neogeo", "neo-geo-cd": "neogeocd",
    "neo-geo-pocket": "ngp", "neo-geo-pocket-color": "ngpc",
    "arcade": "arcade", "fbneo": "fbneo", "fba": "fba", "mame": "mame",
    "mame-advmame": "mame-advmame", "cps1": "cps1", "cps2": "cps2", "cps3": "cps3",
    "fbneo/cps1": "cps1", "fbneo/cps2": "cps2", "fbneo/cps3": "cps3",
    "fba/cps1": "cps1", "fba/cps2": "cps2", "fba/cps3": "cps3", "fba/neogeo": "neogeo",
    "fbneo/neogeo": "neogeo",
    "atari2600": "atari2600", "atari5200": "atari5200", "atari7800": "atari7800",
    "atari8bit": "atari800", "lynx": "atarilynx", "jaguar": "atarijaguar",
    "atari-jaguar-cd": "atarijaguarcd", "atari-st": "atarist",
    "wonderswan": "wonderswan", "wonderswan-color": "wonderswancolor",
    "colecovision": "colecovision", "intellivision": "intellivision", "vectrex": "vectrex",
    "odyssey-2": "odyssey2", "fairchild-channel-f": "channelf",
    "3do": "3do", "philips-cd-i": "cdimono1", "xbox": "xbox", "xbox360": "xbox360",
    "c64": "c64", "vic-20": "vic20", "amiga": "amiga", "amiga-cd32": "amigacd32",
    "acpc": "amstradcpc", "zxs": "zxspectrum", "zx81": "zx81", "msx": "msx", "msx2": "msx2",
    "sharp-x68000": "x68000", "pc-8800-series": "pc88", "pc-9800-series": "pc98",
    "appleii": "apple2", "mac": "macintosh", "dos": "dos", "win": "windows",
    "pico": "pico8", "tic-80": "tic80", "scummvm": "scummvm", "openbor": "openbor",
    "doom": "doom", "rpg-maker": "easyrpg", "arduboy": "arduboy",
    "mega-duck-slash-cougar-boy": "megaduck", "supervision": "supervision",
    "uzebox": "uzebox", "wasm-4": "wasm4",
}

_BATOCERA = {**_ESDE,
             "3ds": "3ds", "sfam": "snes", "famicom": "nes", "ngc": "gamecube",
             "lynx": "lynx", "jaguar": "jaguar", "atari-jaguar-cd": "jaguarcd",
             "wonderswan": "wswan", "wonderswan-color": "wswanc", "odyssey-2": "o2em",
             "philips-cd-i": "cdi", "vic-20": "c20", "amiga": "amiga500", "msx": "msx1",
             "sg1000": "sg1000", "fba": "fbneo", "mame-advmame": "mame", "doom": "prboom",
             "cps1": "fbneo", "cps2": "fbneo", "cps3": "fbneo",
             "fbneo/cps1": "fbneo", "fbneo/cps2": "fbneo", "fbneo/cps3": "fbneo",
             "fba/cps1": "fbneo", "fba/cps2": "fbneo", "fba/cps3": "fbneo"}

_ROCKNIX = {**_ESDE, "colecovision": "coleco", "ngc": "gamecube", "pico": "pico-8",
            "3ds": "3ds"}

#: OnionOS (Miyoo Mini) short upper-case system folders.
_ONION = {
    "nes": "FC", "famicom": "FC", "fds": "FDS", "snes": "SFC", "sfam": "SFC",
    "satellaview": "SATELLAVIEW", "sufami-turbo": "SUFAMI", "gb": "GB", "gbc": "GBC",
    "gba": "GBA", "nds": "NDS", "virtualboy": "VB", "pokemon-mini": "POKE", "g-and-w": "GW",
    "genesis": "MD", "sms": "MS", "gamegear": "GG", "sg1000": "SEGASGONE",
    "segacd": "SEGACD", "sega32": "THIRTYTWOX", "psx": "PS",
    "tg16": "PCE", "turbografx-cd": "PCECD", "supergrafx": "SGFX", "pc-fx": "PCFX",
    "neogeoaes": "NEOGEO", "neogeomvs": "NEOGEO", "neo-geo-cd": "NEOCD",
    "neo-geo-pocket": "NGP", "neo-geo-pocket-color": "NGP",
    "arcade": "ARCADE", "fbneo": "FBNEO", "fba": "FBA", "mame": "ARCADE",
    "mame-advmame": "ARCADE", "cps1": "CPS1", "cps2": "CPS2", "cps3": "CPS3",
    "fbneo/cps1": "CPS1", "fbneo/cps2": "CPS2", "fbneo/cps3": "CPS3",
    "fba/cps1": "CPS1", "fba/cps2": "CPS2", "fba/cps3": "CPS3",
    "fba/neogeo": "NEOGEO", "fbneo/neogeo": "NEOGEO",
    "atari2600": "ATARI", "atari5200": "FIFTYTWOHUNDRED", "atari7800": "SEVENTYEIGHTHUNDRED",
    "atari8bit": "EIGHTHUNDRED", "lynx": "LYNX", "jaguar": "JAGUAR", "atari-st": "ATARIST",
    "wonderswan": "WS", "wonderswan-color": "WS", "colecovision": "COLECO",
    "intellivision": "INTELLIVISION", "vectrex": "VECTREX", "odyssey-2": "ODYSSEY",
    "fairchild-channel-f": "FAIRCHILD", "c64": "COMMODORE", "vic-20": "VIC20",
    "amiga": "AMIGA", "amiga-cd32": "AMIGACD", "acpc": "CPC", "zxs": "ZXS", "msx": "MSX",
    "msx2": "MSX", "sharp-x68000": "X68000", "dos": "DOS", "pico": "PICO", "tic-80": "TIC",
    "scummvm": "SCUMMVM", "doom": "DOOM", "rpg-maker": "EASYRPG",
    "mega-duck-slash-cougar-boy": "MEGADUCK", "supervision": "SUPERVISION", "uzebox": "UZEBOX",
}

#: Spruce OS (Miyoo A30, Flip, TrimUI) keeps Onion's names and adds the
#: systems its faster devices run.
_SPRUCE = {**_ONION, "mame": "MAME2003PLUS", "mame-advmame": "MAME2003PLUS",
           "wonderswan-color": "WSC", "neo-geo-pocket-color": "NGPC", "n64": "N64",
           "dc": "DC", "saturn": "SATURN", "psp": "PSP", "naomi": "NAOMI",
           "atomiswave": "ATOMISWAVE", "arduboy": "ARDUBOY", "openbor": "OPENBOR",
           "pico": "FAKE08"}

#: muOS names folders by short upper-case system code.
_MUOS = {slug: folder.upper() for slug, folder in _ESDE.items()
         if slug not in ("xbox", "xbox360", "ps3", "psvita", "wiiu", "switch", "win", "mac",
                         "3ds", "wii", "ngc", "ps2", "64dd")}
_MUOS.update({
    "genesis": "MD", "sms": "MS", "gamegear": "GG", "tg16": "PCE", "turbografx-cd": "PCECD",
    "colecovision": "COLECO", "acpc": "CPC", "virtualboy": "VB", "wonderswan": "WS",
    "wonderswan-color": "WSC", "supergrafx": "SGFX", "g-and-w": "GW", "neogeoaes": "NEOGEO",
    "neogeomvs": "NEOGEO", "sfam": "SFC", "rpg-maker": "EASYRPG", "pico": "PICO8",
    "lynx": "LYNX", "jaguar": "JAGUAR", "atari-jaguar-cd": "JAGUARCD", "atari8bit": "ATARI800",
    "dc": "DC", "psx": "PSX", "neo-geo-cd": "NEOCD", "pc-fx": "PCFX", "odyssey-2": "ODYSSEY2",
    "sega32": "SEGA32X", "fairchild-channel-f": "CHANNELF", "mame-advmame": "MAME",
    "zxs": "ZXS", "sg1000": "SG1000", "pokemon-mini": "POKEMINI", "atari-st": "ATARIST",
    "amiga-cd32": "AMIGACD32", "sharp-x68000": "X68000", "fds": "FDS", "famicom": "FC",
})

#: MinUI and NextUI read the tag in brackets; the words before it are a label.
_MINUI = {
    "nes": "Nintendo Entertainment System (FC)", "famicom": "Nintendo Entertainment System (FC)",
    "fds": "Famicom Disk System (FDS)", "snes": "Super Nintendo Entertainment System (SFC)",
    "sfam": "Super Nintendo Entertainment System (SFC)", "gb": "Game Boy (GB)",
    "gbc": "Game Boy Color (GBC)", "gba": "Game Boy Advance (GBA)", "n64": "Nintendo 64 (N64)",
    "nds": "Nintendo DS (NDS)", "virtualboy": "Virtual Boy (VB)",
    "pokemon-mini": "Pokemon mini (PKM)", "genesis": "Sega Genesis (MD)",
    "segacd": "Sega CD (MD)", "sega32": "Sega 32X (32X)", "sms": "Sega Master System (SMS)",
    "gamegear": "Sega Game Gear (GG)", "sg1000": "Sega SG-1000 (SG1000)",
    "saturn": "Sega Saturn (SAT)", "dc": "Sega Dreamcast (DC)",
    "psx": "Sony PlayStation (PS)", "psp": "PlayStation Portable (PSP)",
    "tg16": "TurboGrafx-16 (PCE)", "turbografx-cd": "TurboGrafx-CD (PCE)",
    "supergrafx": "SuperGrafx (SGFX)", "neogeoaes": "Neo Geo (NG)", "neogeomvs": "Neo Geo (NG)",
    "neo-geo-cd": "Neo Geo CD (NEOCD)", "neo-geo-pocket": "Neo Geo Pocket (NGP)",
    "neo-geo-pocket-color": "Neo Geo Pocket Color (NGPC)", "arcade": "Arcade (FBN)",
    "fbneo": "FinalBurn Neo (FBN)", "fba": "FinalBurn Alpha (FBA)", "mame": "MAME (MAME)",
    "mame-advmame": "MAME (MAME)", "cps1": "Capcom Play System 1 (CPS1)",
    "cps2": "Capcom Play System 2 (CPS2)", "cps3": "Capcom Play System 3 (CPS3)",
    "fbneo/cps1": "Capcom Play System 1 (CPS1)", "fbneo/cps2": "Capcom Play System 2 (CPS2)",
    "fbneo/cps3": "Capcom Play System 3 (CPS3)", "atari2600": "Atari 2600 (A2600)",
    "atari7800": "Atari 7800 (A7800)", "lynx": "Atari Lynx (LYNX)",
    "wonderswan": "WonderSwan (WS)", "wonderswan-color": "WonderSwan Color (WSC)",
    "colecovision": "ColecoVision (COL)", "pico": "PICO-8 (P8)", "amiga": "Amiga (PUAE)",
}

ROM_TABLES: dict[str, dict[str, str]] = {
    "esde": _ESDE, "batocera": _BATOCERA, "rocknix": _ROCKNIX, "onion": _ONION,
    "spruce": _SPRUCE, "muos": _MUOS, "minui": _MINUI,
}

#: Where each OS wants BIOS files, relative to its BIOS folder. Anything not
#: listed goes to the BIOS folder itself (``.``).
_BIOS_SUBDIRS: dict[str, dict[str, str]] = {
    "esde": {"dc": "dc", "naomi": "dc", "atomiswave": "dc", "ps2": "pcsx2/bios",
             "psp": "PPSSPP", "nds": ".", "fbneo": "fbneo", "fba": "fbneo"},
    "batocera": {"dc": "dc", "naomi": "dc", "atomiswave": "dc", "ps2": "ps2",
                 "fbneo": ".", "fba": "."},
    "rocknix": {"dc": "dc", "naomi": "dc", "atomiswave": "dc", "psp": "PPSSPP"},
    "onion": {},
    "spruce": {"dc": "dc"},
    "muos": {"dc": "dc"},
    "minui": {},
}

#: Top-level folders on a device that are never RomM's. Written as packs so a
#: preset can switch one off where RomM does own the folder.
DEFAULT_PROTECTED = """\
# Handheld Sync protected folders.
# Top-level device folders a projection never writes, replaces or prunes, and
# that a root ROM push excludes as /<pattern>/**. Patterns are case-insensitive
# globs. A [pack] groups patterns so one preset can switch a pack off.

[frontends]
ports
android*
emulators
desktop
kodi
moonlight
steam

[pc-launchers]
lutris
heroic
epic
windows-shortcuts

[device-native]
apps
bios
saves
states
screenshots
"""

#: Folders a projection always leaves alone, inside any system folder:
#: frontend artwork, scraped media and save data the device makes itself.
ALWAYS_PROTECTED = ("@eaDir", "#recycle", ".stversions", "media", "images", "imgs",
                    "videos", "manuals", "saves", "states", "bezels", "cheats")

SEEDED_NAME = ".seeded.json"
_NAME = re.compile(r"^(roms|bios)-[a-z0-9][a-z0-9-]{0,47}$")
_lock = threading.Lock()


def _bios_table(profile: str) -> dict[str, str]:
    table = {slug: "." for slug in ROM_TABLES[profile] if "/" not in slug}
    table.update(_BIOS_SUBDIRS.get(profile, {}))
    if profile == "minui":
        # MinUI keeps each system's BIOS in Bios/<TAG>/, the tag of its ROM folder.
        for slug, folder in _MINUI.items():
            tag = re.search(r"\(([^)]+)\)\s*$", folder)
            if "/" not in slug and tag:
                table[slug] = tag.group(1)
    for slug in ("xbox", "xbox360", "ps3", "psvita", "wiiu", "switch", "win", "mac"):
        table.pop(slug, None)
    return table


def render_table(rows: dict[str, str], header: str) -> str:
    """A mapping as the TSV an operator edits."""
    lines = [f"# {header}", "# romm_slug\ttarget"]
    lines += [f"{key}\t{value}" for key, value in sorted(rows.items())]
    return "\n".join(lines) + "\n"


def bundled_tables() -> dict[str, str]:
    """Every bundled table as {name: TSV text}, e.g. ``roms-onion``."""
    out = {}
    for profile, label in PROFILES.items():
        out[f"roms-{profile}"] = render_table(
            ROM_TABLES[profile], f"{label}: RomM platform -> ROM folder on the device")
        out[f"bios-{profile}"] = render_table(
            _bios_table(profile),
            f"{label}: RomM platform -> BIOS subfolder (. = BIOS root, - = skip; "
            "slug/file -> sub/name renames one file)")
    return out


def _rows(text: str):
    """(line number, key, value) for each row; key is None for a malformed row."""
    for number, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("\t")
        key, value = key.strip(), value.strip()
        if not sep or not key or not value:
            yield number, None, line
            continue
        yield number, key, value


def parse_table(text: str) -> dict[str, str]:
    """``key<TAB>value`` rows; blank lines and ``#`` comments are ignored."""
    return {key.lower(): value for _, key, value in _rows(text) if key is not None}


def safe_folder(value: str) -> bool:
    """Whether a mapped target stays a relative path under the device root."""
    parts = str(value or "").replace("\\", "/").split("/")
    return bool(value) and not value.startswith(("/", "\\")) and ":" not in value and all(
        part not in ("", ".", "..") for part in parts)


def validate_table(name: str, text: str) -> list[str]:
    """Problems with a table an operator saved; empty when it is usable."""
    problems = []
    if not _NAME.match(name or ""):
        problems.append("Name a table roms-<name> or bios-<name> in lower case")
    bios = str(name or "").startswith("bios-")
    for number, key, value in _rows(text):
        if key is None:
            problems.append(f"line {number}: {value[:60]!r} needs a RomM slug, a tab, then a "
                            "folder (comments start with #)")
            continue
        if value in (".", "-"):
            if bios:
                continue  # BIOS root, or skip: only the BIOS planner has these
            problems.append(f"line {number}: {key}: {value!r} only works in a BIOS table; "
                            "give a ROM folder, or delete the row to leave the system out")
            continue
        if not safe_folder(value):
            problems.append(f"line {number}: {key}: {value!r} must be a folder inside the "
                            "device root")
    return problems


class MappingStore:
    """The editable tables and protected folders under ``<data>/handheld``."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.mappings = self.root / "mappings"
        self.protected_path = self.root / "protected-dirs.txt"

    def seed(self) -> list[str]:
        """Copy each bundled table in once; returns the names seeded now."""
        with _lock:
            self.mappings.mkdir(parents=True, exist_ok=True)
            manifest_path = self.mappings / SEEDED_NAME
            try:
                seeded = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                seeded = {}
            if not isinstance(seeded, dict):
                seeded = {}
            added = []
            for name, text in bundled_tables().items():
                if name in seeded:
                    continue
                target = self.mappings / f"{name}.tsv"
                if not target.exists():
                    _write(target, text)
                seeded[name] = True
                added.append(name)
            if added:
                _write(manifest_path, json.dumps(seeded, indent=2, sort_keys=True))
            if not self.protected_path.exists():
                _write(self.protected_path, DEFAULT_PROTECTED)
            return added

    def names(self, kind: str | None = None) -> list[str]:
        self.seed()
        found = sorted(p.stem for p in self.mappings.glob("*.tsv") if _NAME.match(p.stem))
        return [n for n in found if kind is None or n.startswith(kind + "-")]

    def read(self, name: str) -> str:
        if not _NAME.match(name or ""):
            raise ValueError("unknown table")
        self.seed()
        path = self.mappings / f"{name}.tsv"
        if not path.is_file():
            raise FileNotFoundError(name)
        return path.read_text(encoding="utf-8")

    def table(self, name: str) -> dict[str, str]:
        return parse_table(self.read(name))

    def save(self, name: str, text: str) -> dict:
        problems = validate_table(name, text)
        if problems:
            return {"ok": False, "errors": problems}
        self.seed()
        _write(self.mappings / f"{name}.tsv", str(text))
        return {"ok": True, "name": name, "rows": len(parse_table(text))}

    def delete(self, name: str) -> dict:
        if not _NAME.match(name or ""):
            return {"ok": False, "error": "unknown table"}
        path = self.mappings / f"{name}.tsv"
        if path.is_file():
            path.unlink()
        return {"ok": True}

    def restore(self, name: str) -> dict:
        bundled = bundled_tables()
        if name not in bundled:
            return {"ok": False, "error": f"{name} is not a bundled table"}
        self.seed()
        _write(self.mappings / f"{name}.tsv", bundled[name])
        return {"ok": True, "name": name}

    def list(self) -> list[dict]:
        bundled = bundled_tables()
        out = []
        for name in self.names():
            try:
                text = self.read(name)
            except FileNotFoundError:
                continue  # deleted while the list was being read
            out.append({"name": name, "kind": name.split("-", 1)[0],
                        "bundled": name in bundled,
                        "modified": name in bundled and bundled[name] != text,
                        "rows": len(parse_table(text))})
        return out

    # -- protected folders ---------------------------------------------------

    def protected_text(self) -> str:
        self.seed()
        return self.protected_path.read_text(encoding="utf-8")

    def save_protected(self, text: str) -> dict:
        self.seed()
        _write(self.protected_path, str(text))
        return {"ok": True, "packs": sorted(parse_packs(text))}

    def restore_protected(self) -> dict:
        self.seed()
        _write(self.protected_path, DEFAULT_PROTECTED)
        return {"ok": True}

    def protected_patterns(self, disabled_packs=()) -> list[str]:
        """Active patterns, without the packs a preset switched off."""
        packs = parse_packs(self.protected_text())
        off = {str(p).lower() for p in disabled_packs or ()}
        return [pat for pack, pats in packs.items() if pack not in off for pat in pats]


def parse_packs(text: str) -> dict[str, list[str]]:
    """``[pack]`` sections of glob patterns; patterns before any header are ``default``."""
    packs: dict[str, list[str]] = {}
    current = "default"
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower() or "default"
            packs.setdefault(current, [])
            continue
        if "/" in line or "\\" in line or line in (".", ".."):
            continue
        packs.setdefault(current, []).append(line)
    return packs


def is_protected(name: str, patterns) -> bool:
    """Whether a top-level folder name matches a protected pattern (any case)."""
    low = str(name).lower()
    return any(fnmatch.fnmatchcase(low, str(p).lower()) for p in patterns)


def _write(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` through a temp file of this write's own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
