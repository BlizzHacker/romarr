"""Hatari: Atari ST disk images, a TOS image, and hatari.cfg pointed at them.

Hatari keeps ``hatari.cfg`` in its home folder: ``~/.config/hatari`` on
Linux, ``~/Library/Application Support/Hatari`` on macOS and
``%USERPROFILE%\\AppData\\Local\\Hatari`` on Windows. The file is an INI
written ``name = value``. The floppy file selector opens in
``szDiskImageDirectory`` (``[Floppy]``, kept with a trailing separator), and
the TOS ROM comes from ``szTosImageFileName`` (``[ROM]``), whose default is
``tos.img`` in Hatari's shared data folder.

ROMarr copies disks into ``disks/`` and a TOS image into ``tos/tos.img``
under the destination. It sets the disk folder, and points Hatari at the TOS
image only when asked, because a path to a TOS that was never sent would
stop Hatari from starting.
"""

from __future__ import annotations

from ..base import BiosFile, Context, Generated, Option, Placed, Target, join, safe_component
from .common import ini_merger


class Hatari(Target):
    slug = "hatari"
    name = "Hatari"
    kind = "emulator"
    summary = ("Copies Atari ST disk images into a disks folder, sends a TOS image, and "
               "points Hatari's floppy selector at the disks in hatari.cfg.")
    credit = "Hatari is by the Hatari team (hatari.tuxfamily.org)."
    upstream_url = "https://hatari.tuxfamily.org/"
    device_os = ("windows", "macos", "linux")
    sends = ("games", "bios", "settings")
    verified = ("The hatari.cfg folders on each system, the [Floppy] szDiskImageDirectory "
                "and [ROM] szTosImageFileName keys and the name = value format checked "
                "against Hatari's source (src/paths.c, src/configuration.c, src/cfgopts.c) "
                "and manual page. Not run in Hatari.")
    options = (
        Option("cfg", "Write hatari.cfg", kind="bool", default=True,
               help="Set Hatari's floppy folder to the disks folder in hatari.cfg."),
        Option("use_tos", "Use the sent TOS image", kind="bool", default=False,
               help="Also point Hatari at tos/tos.img. Turn on only once ROMarr has "
                    "sent a TOS image, or Hatari will not start."),
    )
    folders = {"atari-st": "disks"}

    def game_path(self, row: dict, ctx: Context) -> str | None:
        if not self.folder_for(row, ctx):
            return None
        return join("disks", safe_component(row.get("filename") or ""))

    def bios(self, ctx: Context) -> list[BiosFile]:
        return [BiosFile("atari-st", "tos.img", "tos/tos.img", required=False,
                         note="Atari TOS ROM. Hatari ships with EmuTOS if you have none.")]

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        if not ctx.opt("cfg", True):
            return []
        sep = "\\" if ctx.path_style == "windows" else "/"
        updates = {"Floppy": {"szDiskImageDirectory": ctx.device_path("disks") + sep}}
        if ctx.opt("use_tos", False):
            updates["ROM"] = {"szTosImageFileName": ctx.device_path("tos/tos.img")}
        merge = ini_merger(updates, ignore_case=False)
        return [Generated("hatari.cfg", merge(""), merge=merge,
                          note="Sets the floppy folder, and the TOS image when asked.")]


TARGET = Hatari()
