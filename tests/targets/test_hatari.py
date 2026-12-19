"""Hatari: disks in disks/, TOS in tos/, hatari.cfg merged in place."""

from __future__ import annotations

from romarr.targets import engine, get
from romarr.targets.base import Context


def _plan(tmp_path, options=None, root="/home/me/.config/hatari", include=("games", "bios", "settings")):
    disk = tmp_path / "Dungeon Master (1987).st"
    disk.write_bytes(b"d")
    bios = tmp_path / "bios"
    bios.mkdir(exist_ok=True)
    (bios / "tos.img").write_bytes(b"t")
    rows = [{"title": "Dungeon Master", "platform": "atarist", "filename": disk.name, "path": str(disk)}]
    target = get("hatari")
    ctx = Context(target.clean_options(options or {}), root, target.device_path_style(root))
    return engine.plan(target, rows, ctx, include=include, bios_folders=[bios])


def test_disks_tos_and_the_floppy_folder(tmp_path):
    plan = _plan(tmp_path)
    ops = {op.rel: op for op in plan.ops}
    assert {"disks/Dungeon Master (1987).st", "tos/tos.img", "hatari.cfg"} == set(ops)
    cfg = ops["hatari.cfg"].content.decode()
    assert cfg == "[Floppy]\nszDiskImageDirectory = /home/me/.config/hatari/disks/\n"


def test_tos_path_only_when_asked(tmp_path):
    cfg = next(op for op in _plan(tmp_path, {"use_tos": True}).ops if op.rel == "hatari.cfg")
    assert "[ROM]\nszTosImageFileName = /home/me/.config/hatari/tos/tos.img\n" in cfg.content.decode()


def test_windows_home_gets_windows_paths(tmp_path):
    root = "C:\\Users\\me\\AppData\\Local\\Hatari"
    cfg = next(op for op in _plan(tmp_path, root=root).ops if op.rel == "hatari.cfg")
    assert "szDiskImageDirectory = C:\\Users\\me\\AppData\\Local\\Hatari\\disks\\" in cfg.content.decode()


def test_an_existing_cfg_keeps_its_settings():
    target = get("hatari")
    ctx = Context(target.clean_options({}), "/h")
    merge = target.files([], ctx)[0].merge
    before = ("[Floppy]\nFastFloppy = TRUE\nszDiskImageDirectory = /old/\n\n"
              "[ROM]\nszTosImageFileName = /usr/share/hatari/tos.img\n")
    after = merge(before)
    assert "szDiskImageDirectory = /h/disks/" in after and "/old/" not in after
    assert "FastFloppy = TRUE" in after
    assert "szTosImageFileName = /usr/share/hatari/tos.img" in after
    assert merge(after) == after
