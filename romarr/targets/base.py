"""What a "send to" plugin is: one device, frontend or emulator ROMarr can fill.

Every target in ``romarr/targets/plugins/`` is a subclass of :class:`Target`
that answers four questions about one destination, and nothing else:

* where each game goes (``game_path``), relative to the folder being filled;
* which BIOS files it wants, under which names (``bios``);
* where a game's save files go, if anywhere (``save_path``);
* which settings or metadata files to write beside the games (``files``).

A target never touches the disk itself. It returns relative POSIX paths and
file contents, and :mod:`romarr.targets.engine` is the only code that writes,
with one set of rules for every target: stay inside the destination, never
delete, never replace a file the operator owns without keeping a backup. That
split is what lets forty targets share one tested writer, and what lets every
target be tested as pure functions on any platform, Android included.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Callable

#: The kinds a target can be. The UI groups cards by these, in this order.
KINDS: dict[str, str] = {
    "frontend": "Frontends and launchers",
    "emulator": "Standalone emulators",
    "handheld": "Handheld and console operating systems",
    "fpga": "FPGA consoles",
    "flashcart": "Flash carts",
    "ode": "Optical drive emulators and console loaders",
}

#: What a target can receive. ``settings`` covers metadata and config files.
SENDS = ("games", "bios", "saves", "settings")

#: Where the target itself runs. ``device`` means dedicated hardware.
DEVICE_OS = ("windows", "macos", "linux", "android", "steamos", "device")

SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,48}")

#: Other names for ROMarr's platform slugs (romarr/platforms.py). Library
#: servers such as RomM file games under their own slugs; every target keys
#: its tables by ROMarr's slugs, and `canon` maps the rest onto them.
PLATFORM_ALIASES: dict[str, str] = {
    "genesis": "genesis-slash-megadrive", "megadrive": "genesis-slash-megadrive",
    "mega-drive": "genesis-slash-megadrive", "md": "genesis-slash-megadrive",
    "tg16": "turbografx16--1", "pce": "turbografx16--1", "pc-engine": "turbografx16--1",
    "turbografx16": "turbografx16--1", "turbografx-16": "turbografx16--1",
    "turbografx-cd": "turbografx-16-slash-pc-engine-cd", "pcecd": "turbografx-16-slash-pc-engine-cd",
    "tgcd": "turbografx-16-slash-pc-engine-cd", "pc-engine-cd": "turbografx-16-slash-pc-engine-cd",
    "odyssey-2": "odyssey-2-slash-videopac-g7000", "odyssey2": "odyssey-2-slash-videopac-g7000",
    "videopac": "odyssey-2-slash-videopac-g7000",
    "zx81": "sinclair-zx81", "appleii": "apple2", "apple-ii": "apple2",
    "gc": "ngc", "gamecube": "ngc", "ps1": "psx", "playstation": "psx", "ps": "psx",
    "dreamcast": "dc", "n3ds": "3ds", "nintendo-ds": "nds", "ds": "nds",
    "gameboy": "gb", "game-boy": "gb", "gameboy-color": "gbc", "gameboy-advance": "gba",
    "super-nintendo": "snes", "super-famicom": "sfam", "sfc": "sfam",
    "nintendo-64": "n64", "sega-cd": "segacd", "megacd": "segacd", "mega-cd": "segacd",
    "32x": "sega32", "sega-32x": "sega32", "master-system": "sms", "gg": "gamegear",
    "game-gear": "gamegear", "ngp": "neo-geo-pocket", "ngpc": "neo-geo-pocket-color",
    "neogeo": "neogeoaes", "neo-geo": "neogeoaes", "neocd": "neo-geo-cd",
    "ws": "wonderswan", "wsc": "wonderswan-color", "vb": "virtualboy",
    "pcfx": "pc-fx", "cdi": "philips-cd-i", "cd-i": "philips-cd-i", "amigacd32": "amiga-cd32",
    "cd32": "amiga-cd32", "jaguarcd": "atari-jaguar-cd", "atarijaguar": "jaguar",
    "atarilynx": "lynx", "atari-lynx": "lynx", "atarist": "atari-st", "st": "atari-st",
    "atari800": "atari8bit", "x68000": "sharp-x68000", "pc88": "pc-8800-series",
    "pc98": "pc-9800-series", "zx-spectrum": "zxs", "zxspectrum": "zxs",
    "amstradcpc": "acpc", "cpc": "acpc", "colecovision": "colecovision", "coleco": "colecovision",
    "intv": "intellivision", "sg-1000": "sg1000", "vita": "psvita", "ps-vita": "psvita",
    "windows": "win", "pc": "win", "msdos": "dos", "ms-dos": "dos", "macintosh": "mac",
    "pet": "cpet", "commodore-pet": "cpet", "fds": "fds",
}


def canon(slug: str) -> str:
    """A platform slug as ROMarr spells it (lower case, aliases resolved)."""
    key = str(slug or "").strip().lower()
    return PLATFORM_ALIASES.get(key, key)

# Names Windows refuses as a file name in any folder, with or without suffix.
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def safe_component(name: str, max_bytes: int = 240, fallback: str = "game") -> str:
    """`name` made safe as ONE file or folder name on FAT32, exFAT and NTFS.

    SD cards for handhelds, flash carts and FPGA consoles are FAT32 or exFAT,
    which refuse ``<>:"/\\|?*``, names ending in a dot or space and the old DOS
    device names. A name is shortened by UTF-8 bytes, keeping its extension,
    because FAT's limit is 255 UTF-16 units and some firmware reads less.
    """
    text = _BAD_CHARS.sub("_", str(name or ""))
    text = text.strip().rstrip(". ")
    if not text or text in (".", ".."):
        text = fallback
    stem, dot, ext = text.rpartition(".")
    if not dot or not stem or len(ext) > 8:
        stem, ext = text, ""
    if stem.split(".")[0].casefold() in _RESERVED:
        stem = "_" + stem
    ext = ("." + ext) if ext else ""
    budget = max(8, max_bytes - len(ext.encode("utf-8")))
    raw = stem.encode("utf-8")
    if len(raw) > budget:
        stem = raw[:budget].decode("utf-8", errors="ignore").rstrip(". ") or fallback
    return stem + ext


def join(*parts: str) -> str:
    """Relative POSIX path from parts, each one already a safe component or path."""
    return posixpath.join(*[p.strip("/") for p in parts if p and p.strip("/")])


def check_rel(rel: str) -> str:
    """`rel` if it is a relative POSIX path that cannot leave its root.

    The engine calls this on everything a target returns, so a target bug can
    at worst skip a file, never write outside the destination.
    """
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        raise ValueError(f"not a relative path: {rel!r}")
    path = PurePosixPath(rel)
    if path.is_absolute() or any(part in ("", ".", "..") for part in rel.split("/")):
        raise ValueError(f"not a relative path: {rel!r}")
    if PureWindowsPath(rel).drive or ":" in rel:
        raise ValueError(f"not a relative path: {rel!r}")
    return str(path)


@dataclass(frozen=True)
class Option:
    """One setting a target offers in its card."""

    key: str
    label: str
    #: text, bool or choice. Paths are text the device understands.
    kind: str = "text"
    default: Any = ""
    help: str = ""
    #: For choice: (value, label) pairs.
    choices: tuple[tuple[str, str], ...] = ()

    def clean(self, value: Any) -> Any:
        """The value as this option allows it, or ValueError."""
        if value is None:
            return self.default
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"{self.key} must be true or false")
            return value
        if not isinstance(value, str):
            raise ValueError(f"{self.key} must be text")
        value = value.strip()
        if self.kind == "choice":
            if value not in {c for c, _ in self.choices}:
                raise ValueError(f"{self.key} must be one of "
                                 + ", ".join(c for c, _ in self.choices))
            return value
        if len(value) > 512 or any(ord(ch) < 32 for ch in value):
            raise ValueError(f"{self.key} is too long or holds control characters")
        return value


@dataclass(frozen=True)
class BiosFile:
    """One firmware file a target wants, and where it goes on the device."""

    #: The ROMarr platform slug it belongs to; it is only sent when that
    #: platform is sent, unless the operator asks for every BIOS.
    platform: str
    #: The file name to look for in ROMarr's BIOS folders (case ignored).
    name: str
    #: Where it goes, relative to the destination.
    dest: str
    #: The one dump the target accepts, when it checks; empty means any.
    md5: str = ""
    required: bool = True
    note: str = ""
    #: Other names the same dump is commonly kept under.
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Generated:
    """A settings or metadata file the target writes."""

    rel: str
    content: str | bytes
    #: Given the file already on the device, return the merged text. Without
    #: one, an existing different file is left alone (or replaced with a
    #: backup when the operator asks to overwrite).
    merge: Callable[[str], str] | None = None
    note: str = ""


@dataclass
class Placed:
    """A game the plan places, as `files` sees it."""

    row: dict
    rel: str
    #: The same file as the device will see it (see Context.device_path).
    device_path: str
    folder: str


@dataclass
class Context:
    """What a target knows about one send: its options and the device root."""

    options: dict
    #: The destination as the device sees it, e.g. ``/media/fat`` or ``E:\\``.
    device_root: str = ""
    path_style: str = "posix"
    extra: dict = field(default_factory=dict)

    def opt(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)

    def device_path(self, rel: str) -> str:
        """`rel` as an absolute path on the device, in its own path style."""
        root = self.device_root or ("C:\\" if self.path_style == "windows" else "/")
        parts = [p for p in rel.split("/") if p]
        if self.path_style == "windows":
            return str(PureWindowsPath(root).joinpath(*parts))
        if self.path_style == "android" or root.startswith("/"):
            return str(PurePosixPath(root).joinpath(*parts))
        return str(PurePosixPath("/" + root.lstrip("/")).joinpath(*parts))


class Target:
    """One place ROMarr can send games to. Subclass it in ``targets/plugins``."""

    slug: str = ""
    name: str = ""
    kind: str = "frontend"
    summary: str = ""
    #: Who made the device, frontend or emulator, and where it lives.
    credit: str = ""
    upstream_url: str = ""
    licence_note: str = ("Written for ROMarr from the project's public "
                         "documentation; no code or data is copied.")
    #: Where the target runs. Every target is *served* by ROMarr on any
    #: platform ROMarr runs on; this says where the device or program is.
    device_os: tuple[str, ...] = ("device",)
    sends: tuple[str, ...] = ("games",)
    path_style: str = "posix"
    #: What the destination folder usually is on the device, shown as a hint
    #: and used for paths inside generated files when none is given.
    default_root: str = ""

    def device_path_style(self, root: str) -> str:
        """Path style used for configuration consumed by the target device.

        A root with a Windows drive or share (``E:\\MAME``, ``\\\\pc\\games``)
        is written in Windows style whatever the target's usual style, so a
        program run on Windows gets paths it can open.
        """
        if root and not root.startswith("/") and PureWindowsPath(root).is_absolute():
            return "windows"
        return self.path_style
    #: How the layout was checked, said plainly in the card and the README.
    verified: str = "Checked against the project's documentation, not on the device."
    options: tuple[Option, ...] = ()
    #: Bytes from the start of each game the engine reads into row["_header"]
    #: (at most 1 MiB); 0 reads nothing. For devices that name games by an
    #: ID stored in the file. The target must still place a game without one.
    header_bytes: int = 0
    #: ROMarr platform slug -> folder name on the device.
    folders: dict[str, str] = {}

    # ---------------------------------------------------------------- shape
    def platforms(self) -> dict[str, str]:
        """Platforms this target accepts: ROMarr slug -> device folder."""
        return dict(self.folders)

    def folder_for(self, row: dict, ctx: Context) -> str | None:
        """The device folder for `row`'s platform, or None when it has none.

        Tables are keyed by ROMarr's platform slugs; a row from a library
        server that spells the slug its own way is mapped first.
        """
        table = self.platforms()
        raw = str(row.get("platform") or "").lower()
        return table.get(raw) or table.get(canon(raw))

    def game_path(self, row: dict, ctx: Context) -> str | None:
        """Where `row`'s file goes, relative to the destination; None skips it."""
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        return join(folder, safe_component(row.get("filename") or
                                           PurePosixPath(str(row.get("path") or "")).name))

    def companion_path(self, row: dict, game_rel: str, name: str, ctx: Context) -> str | None:
        """Where a file a cue, gdi or m3u names goes: beside the game by default."""
        return join(posixpath.dirname(game_rel), safe_component(name))

    def bios(self, ctx: Context) -> list[BiosFile]:
        return []

    def save_path(self, row: dict, game_rel: str, save_name: str, ctx: Context) -> str | None:
        """Where a save file found beside the game goes; None leaves it."""
        return None

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        """Settings and metadata to write for the games being placed."""
        return []

    # ------------------------------------------------------------ describe
    def describe(self) -> dict:
        return {
            "slug": self.slug, "name": self.name, "kind": self.kind,
            "kind_label": KINDS.get(self.kind, self.kind),
            "summary": self.summary, "credit": self.credit,
            "upstream_url": self.upstream_url, "licence_note": self.licence_note,
            "device_os": list(self.device_os), "sends": list(self.sends),
            "path_style": self.path_style, "default_root": self.default_root,
            "verified": self.verified,
            "platforms": sorted(self.platforms()),
            "options": [
                {"key": o.key, "label": o.label, "kind": o.kind, "default": o.default,
                 "help": o.help, "choices": [list(c) for c in o.choices]}
                for o in self.options],
            "docs": f"docs/targets/{self.slug.upper()}.md",
        }

    def clean_options(self, raw: Any) -> dict:
        """The request's options checked against this target's own list."""
        raw = raw if isinstance(raw, dict) else {}
        unknown = set(raw) - {o.key for o in self.options}
        if unknown:
            raise ValueError("unknown option: " + ", ".join(sorted(unknown)))
        return {o.key: o.clean(raw.get(o.key)) for o in self.options}


def validate_target(target: Target) -> list[str]:
    """Problems with a target's declaration; the registry refuses any."""
    problems = []
    if not SLUG_RE.fullmatch(target.slug or ""):
        problems.append(f"bad slug {target.slug!r}")
    if not target.name or not target.summary or not target.credit:
        problems.append(f"{target.slug}: name, summary and credit are required")
    if target.kind not in KINDS:
        problems.append(f"{target.slug}: unknown kind {target.kind!r}")
    if not target.sends or any(s not in SENDS for s in target.sends):
        problems.append(f"{target.slug}: sends must be from {SENDS}")
    if any(o not in DEVICE_OS for o in target.device_os):
        problems.append(f"{target.slug}: device_os must be from {DEVICE_OS}")
    if target.path_style not in ("posix", "windows", "android"):
        problems.append(f"{target.slug}: path_style must be posix, windows or android")
    keys = [o.key for o in target.options]
    if len(keys) != len(set(keys)):
        problems.append(f"{target.slug}: duplicate option keys")
    for slug, folder in target.platforms().items():
        try:
            check_rel(folder)
        except ValueError:
            problems.append(f"{target.slug}: folder for {slug} is not relative: {folder!r}")
    return problems
