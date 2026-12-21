"""xemu: original Xbox games, the boot and flash ROMs, and xemu.toml.

xemu keeps ``xemu.toml`` in SDL's preference folder for ``xemu/xemu``
(``%APPDATA%\\xemu\\xemu`` on Windows, ``~/.local/share/xemu/xemu`` on Linux,
``~/Library/Application Support/xemu/xemu`` on macOS), or beside the program
when an ``xemu.toml`` is already there (portable mode). The game browser
lists ``games_dir`` in ``[general]``; the MCPX boot ROM and the flash ROM
are ``bootrom_path`` and ``flashrom_path`` in ``[sys.files]``.

ROMarr copies games into ``games/`` and the ROMs into ``bios/``, sets
``games_dir``, and points xemu at the ROMs only when asked, so a send never
replaces ROM paths that already work with ones to files that were not sent.
"""

from __future__ import annotations

from ..base import BiosFile, Context, Generated, Option, Placed, Target, join, safe_component
from .common import ini_merger


def toml_string(value: str) -> str:
    """``value`` as a TOML string: a literal string when it can be one."""
    if "'" not in value and "\n" not in value:
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


class Xemu(Target):
    slug = "xemu"
    name = "xemu"
    kind = "emulator"
    summary = ("Copies original Xbox games into a games folder xemu lists, sends the MCPX "
               "boot ROM and flash ROM, and sets them in xemu.toml.")
    credit = "xemu is by the xemu project and its contributors (xemu.app)."
    upstream_url = "https://xemu.app/"
    device_os = ("windows", "macos", "linux")
    sends = ("games", "bios", "settings")
    verified = ("The xemu.toml location (SDL preference folder, or portable beside the "
                "program), games_dir in [general] and bootrom_path and flashrom_path in "
                "[sys.files] checked against xemu's source (ui/xemu-settings.cc, "
                "config_spec.yml). Not run in xemu.")
    options = (
        Option("toml", "Write xemu.toml", kind="bool", default=True,
               help="Set xemu's games folder in xemu.toml."),
        Option("use_bios", "Use the sent ROMs", kind="bool", default=False,
               help="Also point xemu at bios/mcpx_1.0.bin and bios/Complex_4627.bin. Turn "
                    "on only once ROMarr has sent both, or xemu cannot boot."),
    )
    folders = {"xbox": "games"}

    def game_path(self, row: dict, ctx: Context) -> str | None:
        if not self.folder_for(row, ctx):
            return None
        return join("games", safe_component(row.get("filename") or ""))

    def bios(self, ctx: Context) -> list[BiosFile]:
        return [
            BiosFile("xbox", "mcpx_1.0.bin", "bios/mcpx_1.0.bin",
                     note="MCPX boot ROM; xemu needs it to start a game."),
            BiosFile("xbox", "Complex_4627.bin", "bios/Complex_4627.bin",
                     note="Xbox flash ROM (BIOS); xemu needs one to start a game.",
                     aliases=("Complex_4627v1.03.bin",)),
        ]

    def files(self, placed: list[Placed], ctx: Context) -> list[Generated]:
        if not ctx.opt("toml", True):
            return []
        updates = {"general": {"games_dir": toml_string(ctx.device_path("games"))}}
        if ctx.opt("use_bios", False):
            updates["sys.files"] = {
                "bootrom_path": toml_string(ctx.device_path("bios/mcpx_1.0.bin")),
                "flashrom_path": toml_string(ctx.device_path("bios/Complex_4627.bin")),
            }
        merge = ini_merger(updates, ignore_case=False, comment_chars="#")
        return [Generated("xemu.toml", merge(""), merge=merge,
                          note="Sets the games folder, and the ROMs when asked.")]


TARGET = Xemu()
