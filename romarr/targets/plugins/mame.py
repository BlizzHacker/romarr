"""MAME: arcade sets into a roms folder, and that folder added to mame.ini.

MAME reads ROM sets (one zip per game, named as MAME names it) from every
folder in its ``rompath`` option, a semicolon-separated list whose default is
``roms``. ``mame.ini`` holds one option per line as ``name<spaces>value``, not
``name = value``. ROMarr copies the sets into ``roms/`` under the destination
and adds that folder to ``rompath``, keeping every folder already listed.

Sets must already match the MAME version that will run them: ROMarr copies
what is in the library and does not rebuild or check romsets.
"""

from __future__ import annotations

import re

from ..base import BiosFile, Context, Generated, Option, Placed, Target, join, safe_component

ROMPATH_DEFAULT = "roms"
_LINE = re.compile(r"^(\s*)(rompath)(\s+)", re.IGNORECASE)


def _cut_comment(value: str) -> tuple[str, str]:
    """``value`` split at the first ``#`` outside quotes, as MAME reads it."""
    inquotes = False
    for index, char in enumerate(value):
        if char == '"':
            inquotes = not inquotes
        elif char == "#" and not inquotes:
            head = value[:index].rstrip()
            return head, value[len(head):]
    return value, ""


def _split(value: str) -> list[str]:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return [part for part in (p.strip() for p in value.split(";")) if part]


def _join(parts: list[str]) -> str:
    text = ";".join(parts)
    return f'"{text}"' if " " in text else text


def rompath_merge(existing: str, folder: str) -> str:
    """``existing`` mame.ini with ``folder`` added to rompath, nothing else changed.

    Folders already listed stay first and in order; a missing rompath line is
    added with MAME's default folder kept in front of ours.
    """
    newline = "\r\n" if "\r\n" in existing else "\n"
    lines = existing.splitlines()
    for index, line in enumerate(lines):
        match = _LINE.match(line)
        if not match or line.lstrip().startswith("#"):
            continue
        value, comment = _cut_comment(line[match.end():].rstrip())
        parts = _split(value)
        if folder not in parts:
            parts.append(folder)
        gap = match.group(3) if match.group(3) else " "
        lines[index] = f"{match.group(1)}{match.group(2)}{gap}{_join(parts)}{comment}"
        return newline.join(lines) + newline
    entry = f"rompath                   {_join([ROMPATH_DEFAULT, folder])}"
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(entry)
    return newline.join(lines) + newline


class Mame(Target):
    slug = "mame"
    name = "MAME"
    kind = "emulator"
    summary = ("Copies arcade and Neo Geo sets into a roms folder and adds it to MAME's "
               "rompath in mame.ini, keeping the folders you already have.")
    credit = "MAME is by the MAME team (mamedev.org)."
    upstream_url = "https://www.mamedev.org/"
    device_os = ("windows", "macos", "linux")
    sends = ("games", "bios", "settings")
    verified = ("The rompath option, its semicolon-separated format and its default "
                "(roms) checked against MAME's option table (src/emu/emuopts.cpp); the "
                "mame.ini line format against MAME's own generated ini. Not run in MAME.")
    options = (
        Option("ini", "Write mame.ini", kind="bool", default=True,
               help="Add the roms folder to rompath in mame.ini in the destination."),
    )
    folders = {"arcade": "roms", "neogeomvs": "roms", "neogeoaes": "roms"}

    def game_path(self, row: dict, ctx: Context) -> str | None:
        if not self.folder_for(row, ctx):
            return None
        return join("roms", safe_component(row.get("filename") or ""))

    def bios(self, ctx: Context) -> list[BiosFile]:
        return [BiosFile(platform, "neogeo.zip", "roms/neogeo.zip",
                         note="Neo Geo BIOS set; every Neo Geo game needs it.")
                for platform in ("neogeomvs", "neogeoaes")]

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        if not ctx.opt("ini", True):
            return []
        folder = ctx.device_path("roms")
        return [Generated("mame.ini", rompath_merge("", folder),
                          merge=lambda old: rompath_merge(old, folder),
                          note="Adds the roms folder to rompath.")]


TARGET = Mame()
