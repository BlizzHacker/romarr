"""Flycast: Dreamcast games, the Dreamcast BIOS, and the games folder in emu.cfg.

Flycast keeps its BIOS in a ``data`` folder inside its data folder
(``~/.local/share/flycast/data/dc_boot.bin`` on Linux, ``data/`` beside the
program on Windows). It finds games in every folder of the
``Dreamcast.ContentPath`` option, a semicolon-separated list in the
``[config]`` section of ``emu.cfg``, written ``name = value``. A folder that
holds a semicolon, or starts with a quote, is quoted with doubled quotes.

ROMarr puts each game in its own folder under ``games/`` so that a GDI or
CUE keeps its tracks beside it, and adds ``games`` to ContentPath, keeping
every folder already listed.
"""

from __future__ import annotations

import posixpath

from ..base import BiosFile, Context, Generated, Option, Placed, Target, join, safe_component
from .common import disc_folder_name, ini_get, ini_merge

SECTION = "config"
KEY = "Dreamcast.ContentPath"


def split_paths(value: str | None) -> list[str]:
    """Flycast's list format: ``a;b;"c;d"`` -> ``["a", "b", "c;d"]``."""
    value = value or ""
    out: list[str] = []
    i = 0
    while i < len(value):
        if value[i] == '"':
            i += 1
            part = ""
            while i < len(value):
                if value[i] == '"':
                    if i + 1 < len(value) and value[i + 1] == '"':
                        part += '"'
                        i += 2
                        continue
                    i += 1
                    break
                part += value[i]
                i += 1
            out.append(part)
            if i < len(value) and value[i] == ";":
                i += 1
            continue
        end = value.find(";", i)
        end = len(value) if end < 0 else end
        out.append(value[i:end])
        i = end + 1
    return [part for part in out if part]


def join_paths(parts: list[str]) -> str:
    def quote(part: str) -> str:
        if ";" in part or part.startswith('"'):
            return '"' + part.replace('"', '""') + '"'
        return part
    return ";".join(quote(part) for part in parts)


def content_path_merge(existing: str, folder: str) -> str:
    """``existing`` emu.cfg with ``folder`` added to Dreamcast.ContentPath."""
    parts = split_paths(ini_get(existing, SECTION, KEY))
    if folder not in parts:
        parts.append(folder)
    return ini_merge(existing, {SECTION: {KEY: join_paths(parts)}})


class Flycast(Target):
    slug = "flycast"
    name = "Flycast"
    kind = "emulator"
    summary = ("Copies Dreamcast games into one folder each, the Dreamcast BIOS into "
               "Flycast's data folder, and adds the games folder to emu.cfg.")
    credit = "Flycast is by flyinghead and its contributors."
    upstream_url = "https://github.com/flyinghead/flycast"
    device_os = ("windows", "macos", "linux", "android")
    sends = ("games", "bios", "settings")
    verified = ("The data/dc_boot.bin location checked against Flycast's manual page; the "
                "Dreamcast.ContentPath option, its [config] section, its semicolon list "
                "and quoting checked against Flycast's source (core/cfg/option.cpp and "
                "option.h), and the name = value line format against its ini writer. "
                "Not run in Flycast.")
    options = (
        Option("cfg", "Write emu.cfg", kind="bool", default=True,
               help="Add the games folder to Flycast's content locations in emu.cfg. "
                    "On Linux, emu.cfg is in ~/.config/flycast, not the data folder."),
    )
    folders = {"dc": "games"}

    def game_path(self, row: dict, ctx: Context) -> str | None:
        if not self.folder_for(row, ctx):
            return None
        name = safe_component(row.get("filename")
                              or posixpath.basename(str(row.get("path") or "")))
        return join("games", disc_folder_name(name), name)

    def bios(self, ctx: Context) -> list[BiosFile]:
        return [BiosFile("dc", "dc_boot.bin", "data/dc_boot.bin",
                         required=False,
                         note="Dreamcast BIOS. Flycast can boot most games without it.")]

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        if not ctx.opt("cfg", True):
            return []
        folder = ctx.device_path("games")
        return [Generated("emu.cfg", content_path_merge("", folder),
                          merge=lambda old: content_path_merge(old, folder),
                          note="Adds the games folder to Flycast's content locations.")]


TARGET = Flycast()
