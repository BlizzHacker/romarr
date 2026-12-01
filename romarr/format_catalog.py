"""Which format suits which player, and what ROMarr can actually write.

Choosing a format is a question about the *player*, not the file. A PlayStation
2 disc image belongs in a CHD for PCSX2 and in a ZSO for Open PS2 Loader on a
real console; the same Wii disc belongs in an RVZ for Dolphin and in a WBFS for
a real Wii. Converting before knowing which one you play on is how a library
ends up smaller and unplayable.

This module holds two things and keeps them apart:

  * ``FORMATS`` -- what each target format is, which Compressatorium mode
    writes it, how a result is restored for verification, and what ROMarr
    cannot do with it. A format with no mode is *unsupported*, and says why.
  * the recommendations -- which formats each player reads, loaded from
    ``format_recommendations.json``. That file is ROMarr's own table. It was
    written with reference to the "Recommended formats" section of
    rom-converto's ``docs/formats.md`` (DevYukine/rom-converto, MIT licence):
    ROMarr reimplements the choice, copies none of that text, and credits it
    in ``docs/CONVERSION.md``. An upstream change never becomes a default by
    itself; see ``format_upstream``.

Nothing here touches a file or the network.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .compressatorium import ROMZ_ROM_SUFFIXES
from .platforms import CARTRIDGE, by_slug

_DATA = Path(__file__).with_name("format_recommendations.json")

#: Players that are not emulators in `emulators.CATALOG`: real-hardware loaders
#: and the two pseudo-targets ROMarr offers for a whole platform.
NON_CATALOG_TARGETS: frozenset[str] = frozenset({
    "usb-loader-gx", "opl", "psp-pops", "storage", "universal",
})


@dataclass(frozen=True)
class Format:
    """One target format and what ROMarr can do with it."""

    id: str
    family: str            # what rom-converto and players call it: "chd", "rvz"
    label: str
    extension: str         # output extension; "" when it follows the source
    mode: str = ""         # Compressatorium mode that writes it
    tool: str = ""         # Compressatorium tool id that runs that mode
    restore_mode: str = ""  # the mode that turns the output back into the source
    ratio: tuple[float, float] = (1.0, 1.0)   # typical output / input
    #: Why ROMarr cannot write this format at all ("" when it can).
    unsupported: str = ""
    #: Why a written output cannot be checked against its source byte for byte
    #: ("" when it can). Such an output is never eligible for cleanup.
    unverifiable: str = ""
    #: A plain, uncompressed format: nothing to convert *to*; the answer for a
    #: compressed source is to restore it.
    plain: bool = False

    @property
    def writable(self) -> bool:
        return bool(self.mode) and not self.unsupported


FORMATS: dict[str, Format] = {f.id: f for f in (
    Format("chd-cd", "chd", "CHD (CD)", ".chd", "createcd", "chdman", "extractcd",
           (0.40, 0.70)),
    Format("chd-dvd", "chd", "CHD (DVD)", ".chd", "createdvd", "chdman", "extractdvd",
           (0.55, 0.85)),
    Format("chd-gd", "chd", "CHD (GD-ROM)", ".chd", "createcd", "chdman", "extractcd",
           (0.45, 0.85),
           unverifiable="Extracting a GD-ROM CHD writes a cue sheet and drops the "
                        "gaps between tracks, so the restored copy cannot match "
                        "the .gdi set byte for byte"),
    Format("rvz", "rvz", "RVZ", ".rvz", "dolphin_rvz", "dolphin", "dolphin_iso",
           (0.45, 0.85)),
    Format("wia", "wia", "WIA", ".wia", "dolphin_wia", "dolphin", "dolphin_iso",
           (0.55, 0.90)),
    Format("gcz", "gcz", "GCZ", ".gcz", "dolphin_gcz", "dolphin", "dolphin_iso",
           (0.60, 0.95)),
    Format("cso", "cso", "CSO", ".cso", "cso_compress", "cso", "cso_decompress",
           (0.55, 0.95)),
    Format("zso", "zso", "ZSO", ".zso", "zso_compress", "cso", "cso_decompress",
           (0.70, 0.97)),
    Format("z3ds", "z3ds", "Z3DS", "", "z3ds_compress", "z3ds", "z3ds_decompress",
           (0.50, 0.90)),
    Format("nsz", "nsz", "NSZ / XCZ", "", "nsz_compress", "nsz", "nsz_decompress",
           (0.60, 0.90)),
    Format("wux", "wux", "WUX", ".wux", "jwud_compress", "jwud", "jwud_decompress",
           (0.55, 0.95)),
    Format("7z", "7z", "7z archive", ".7z", "romz_7z", "romz", "romz_extract",
           (0.40, 0.95)),
    Format("zip", "zip", "zip archive", ".zip", "romz_zip", "romz", "romz_extract",
           (0.50, 1.00)),
    Format("zar", "zar", "ZAR", ".zar", "zar_compress", "rom_converto", "",
           (0.50, 0.95),
           unverifiable="Compressatorium has no mode that extracts a ZAR, so "
                        "the output cannot be restored and compared"),
    Format("xiso", "xiso", "XISO", ".iso", "xiso_rewrite", "xiso", "",
           (0.50, 1.00),
           unverifiable="XISO trims padding from the disc image; the original "
                        "cannot be rebuilt from it, so nothing can be compared"),
    Format("pbp", "pbp", "PS1 EBOOT.PBP", ".pbp",
           unsupported="Compressatorium has no PlayStation-to-PBP mode. "
                       "rom-converto's `psx to-pbp` makes EBOOTs, but ROMarr "
                       "does not drive it"),
    Format("wua", "wua", "WUA", ".wua",
           unsupported="Compressatorium has no WUA mode; its jwud tool writes "
                       "WUX, which Cemu also reads"),
    Format("wbfs", "wbfs", "WBFS", ".wbfs",
           unsupported="Compressatorium's dolphin tool writes RVZ, WIA, GCZ and "
                       "ISO, not WBFS"),
    Format("nsp", "nsp", "NSP", ".nsp", plain=True),
    Format("xci", "xci", "XCI", ".xci", plain=True),
    Format("iso", "iso", "ISO", ".iso", plain=True),
)}

#: Compressed container extensions -> the format family they belong to. A
#: source in one of these is already compressed: the answer for it is
#: "already there" or "restore it first", never a second compression.
COMPRESSED_FAMILY: dict[str, str] = {
    ".chd": "chd", ".rvz": "rvz", ".wia": "wia", ".gcz": "gcz",
    ".cso": "cso", ".zso": "zso", ".dax": "cso",
    ".zcci": "z3ds", ".zcia": "z3ds", ".zcxi": "z3ds", ".z3dsx": "z3ds",
    ".z3ds": "z3ds", ".nsz": "nsz", ".xcz": "nsz", ".wux": "wux",
    ".zar": "zar", ".7z": "7z", ".zip": "zip", ".wua": "wua", ".wbfs": "wbfs",
}

#: Extensions Z3DS accepts, and what each becomes.
Z3DS_OUTPUT: dict[str, str] = {".cci": ".zcci", ".3ds": ".zcci", ".cia": ".zcia",
                               ".cxi": ".zcxi", ".3dsx": ".z3dsx"}
NSZ_OUTPUT: dict[str, str] = {".nsp": ".nsz", ".xci": ".xcz"}


def output_extension(fmt: Format, source: Path) -> str:
    """The extension `fmt` writes for `source` ("" when the source cannot use it)."""
    suffix = source.suffix.lower()
    if fmt.id == "z3ds":
        return Z3DS_OUTPUT.get(suffix, "")
    if fmt.id == "nsz":
        return NSZ_OUTPUT.get(suffix, "")
    return fmt.extension


@lru_cache(maxsize=1)
def load() -> dict:
    """The recommendations file, parsed once. Raises on a malformed file."""
    with _DATA.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if data.get("schema") != 1:
        raise ValueError("format_recommendations.json: unknown schema")
    return data


def upstream() -> dict:
    """Where the recommendations were checked against, for the report."""
    return dict(load()["upstream"])


def players_for(platform: str) -> dict[str, dict]:
    """The players ROMarr has a recommendation for on `platform`, in order."""
    data = load()
    entry = data["platforms"].get(platform)
    if entry:
        return dict(entry["players"])
    spec = by_slug(platform)
    if spec is not None and spec.media == CARTRIDGE and \
            any(ext in ROMZ_ROM_SUFFIXES for ext in spec.extensions):
        return dict(data["cartridge"]["players"])
    return {}


def formats_of(spec: dict) -> list[str]:
    """Every format a player reads: the recommended ones, then the others it reads."""
    return list(spec["formats"]) + list(spec.get("also_reads", ()))


def default_player(platform: str) -> str:
    """The player ROMarr assumes when the operator names none."""
    entry = load()["platforms"].get(platform)
    if entry:
        return str(entry["default_player"])
    players = players_for(platform)
    return "universal" if "universal" in players else next(iter(players), "")


def platforms() -> list[str]:
    """Every platform with a platform-specific recommendation."""
    return sorted(load()["platforms"])
