"""Attract-Mode and Attract-Mode Plus: romlists and emulator files.

Attract-Mode reads one ``emulators/<name>.cfg`` per system (where the ROMs
are, which extensions, which program launches them) and one
``romlists/<name>.txt`` listing the games, semicolon-separated, with a header
line naming the columns. Both are plain text in the Attract-Mode config folder
(``~/.attract`` on Linux and macOS, beside ``attract.exe`` on Windows).

ROMarr writes the games into ``roms/<system>/`` under the destination, one
emulator file per system that points at that folder, and one romlist per
system. The launch command is the operator's choice (an option): ROMarr does
not guess which emulator someone uses.
"""

from __future__ import annotations

from pathlib import PureWindowsPath

from ..base import Context, Generated, Option, Placed, Target, join, safe_component
from .common import ESDE_STYLE_FOLDERS, group_by_folder

#: The romlist columns, in Attract-Mode's own order.
COLUMNS = ("Name", "Title", "Emulator", "CloneOf", "Year", "Manufacturer", "Category",
           "Players", "Rotation", "Control", "Status", "DisplayCount", "DisplayType",
           "AltRomname", "AltTitle", "Extra", "Buttons")


def _field(value) -> str:
    """One romlist field: the format has no quoting, so ; and newlines go."""
    return " ".join(str(value or "").replace(";", ",").split())


class AttractMode(Target):
    slug = "attract-mode"
    name = "Attract-Mode / Attract-Mode Plus"
    kind = "frontend"
    summary = ("Copies games into per-system folders and writes Attract-Mode's "
               "romlists and emulator files, so each system appears with its "
               "games, titles, years and genres.")
    credit = ("Attract-Mode is by Andrew Mickelson (attractmode.org); Attract-Mode "
              "Plus is its community continuation by Oomek.")
    upstream_url = "https://github.com/mickelson/attract"
    device_os = ("windows", "macos", "linux")
    sends = ("games", "settings")
    verified = ("Romlist columns and emulator keys checked against Attract-Mode's "
                "documentation; not run in Attract-Mode itself.")
    options = (
        Option("executable", "Emulator program", default="retroarch",
               help="What Attract-Mode runs for every system, e.g. retroarch or a full path."),
        Option("args", "Emulator arguments", default='"[romfilename]"',
               help="[romfilename] is the game's full path; add -L <core> for RetroArch."),
    )
    folders = dict(ESDE_STYLE_FOLDERS)

    def device_path_style(self, root: str) -> str:
        return "windows" if PureWindowsPath(root).is_absolute() else "posix"

    def game_path(self, row: dict, ctx: Context) -> str | None:
        folder = self.folder_for(row, ctx)
        if not folder:
            return None
        return join("roms", folder, safe_component(row.get("filename") or ""))

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        out = []
        for folder, games in group_by_folder(placed).items():
            system = folder.rsplit("/", 1)[-1]
            exts = sorted({("." + g.rel.rsplit(".", 1)[-1].lower()) for g in games if "." in g.rel})
            rompath = ctx.device_path(folder)
            cfg = "\n".join((
                "# Written by ROMarr for Attract-Mode",
                f"executable           {ctx.opt('executable') or 'retroarch'}",
                f"args                 {ctx.opt('args') or '\"[romfilename]\"'}",
                f"rompath              {rompath}",
                f"romext               {';'.join(exts)}",
                f"system               {system}",
                "",
            ))
            out.append(Generated(join("emulators", f"{system}.cfg"), cfg))
            lines = ["#" + ";".join(COLUMNS)]
            for game in sorted(games, key=lambda g: str(g.row.get("title") or "").casefold()):
                row = game.row
                stem = game.rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                values = {"Name": stem, "Title": row.get("title") or stem, "Emulator": system,
                          "Year": str(row.get("releasedate") or "")[:4],
                          "Manufacturer": row.get("developer") or row.get("publisher") or "",
                          "Category": row.get("genre") or "",
                          "Players": row.get("players") or ""}
                lines.append(";".join(_field(values.get(c, "")) for c in COLUMNS))
            out.append(Generated(join("romlists", f"{system}.txt"), "\n".join(lines) + "\n"))
        return out


TARGET = AttractMode()
