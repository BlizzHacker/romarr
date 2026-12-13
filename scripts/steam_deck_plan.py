#!/usr/bin/env python3
"""Prepare a read-only, account-specific Steam Deck handoff. Never installs it."""
from __future__ import annotations

import argparse
import secrets
from contextlib import ExitStack
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import zipfile

if __package__:
    from . import steam_shortcuts as shortcuts
else:
    import steam_shortcuts as shortcuts

ART_SUFFIXES = ("p", "_hero", "_logo", "_icon")
ART_LIMIT = 4 * 1024 * 1024
ART_TOTAL = 32 * 1024 * 1024
ARCHIVE_LIMIT = 2 * shortcuts.MAX_INPUT + ART_TOTAL + 1024 * 1024


def _dig(data):
    return hashlib.sha256(data).hexdigest()


def _folder(name, parent=None):
    if not sys.platform.startswith("linux"):
        raise ValueError("The Steam Deck plan requires a Linux filesystem chooser.")
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                   dir_fd=parent)


def _path_folders(stack, folder):
    """Open every component; reject ambient relative paths and links."""
    folder = Path(folder)
    if not folder.is_absolute() or folder.anchor != "/" or ".." in folder.parts:
        raise ValueError("Select the actual absolute directory, not an alias.")
    fd = _folder("/")
    stack.callback(os.close, fd)
    for name in folder.parts[1:]:
        fd = _folder(name, fd)
        stack.callback(os.close, fd)
    return fd


def _read(fd, name, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as src:
        before = os.fstat(src.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
            raise ValueError("A selected input is not a supported regular file.")
        data = src.read(limit + 1)
        after = os.fstat(src.fileno())
        if len(data) != before.st_size or (before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("A selected input changed; preview again.")
        return data


def _occupied(fd, name):
    # Include both .png and .jpg because an existing alternate art type also
    # represents operator data; dangling links occupy their names too.
    for suffix in (".png", ".jpg", ".jpeg", ".PNG", ".JPG", ".JPEG"):
        try:
            os.stat(name + suffix, dir_fd=fd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            continue
    return False


def _png(data):
    if len(data) < 45 or data[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR":
        raise ValueError("Select bounded PNG artwork for the handoff.")
    w, h = struct.unpack(">II", data[16:24])
    if not (0 < w <= 4096 and 0 < h <= 4096):
        raise ValueError("PNG dimensions exceed the handoff limit.")
    return data


def build_plan(steam_root, user, manifest, art_folder=None):
    """Return exactly scoped proposed bytes, backing them with the original hash."""
    if (not isinstance(user, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", user)
            or int(user) > 2**32 - 1):
        raise ValueError("Choose the numeric Steam userdata account explicitly.")
    with ExitStack() as stack:
        root_fd = _path_folders(stack, steam_root)
        parent = root_fd
        for part in ("userdata", user, "config"):
            parent = _folder(part, parent)
            stack.callback(os.close, parent)
        original = _read(parent, "shortcuts.vdf", shortcuts.MAX_INPUT)
        merged, summary = shortcuts.merge(original, manifest)
        new_ids = sorted(shortcuts.inspect_vdf(merged)[2] - shortcuts.inspect_vdf(original)[2])
        added_art = {}
        blocked_art = []
        if art_folder is not None and new_ids:
            assets = _path_folders(stack, art_folder)
            try:
                existing_grid = _folder("grid", parent)
            except FileNotFoundError:
                existing_grid = None
            if existing_grid is not None:
                stack.callback(os.close, existing_grid)
            total = 0
            for app_id in new_ids:
                for suffix in ART_SUFFIXES:
                    stem = str(app_id) + suffix
                    try:
                        data = _png(_read(assets, stem + ".png", ART_LIMIT))
                    except FileNotFoundError:
                        continue
                    if existing_grid is not None and _occupied(existing_grid, stem):
                        blocked_art.append(stem)
                        continue
                    total += len(data)
                    if total > ART_TOTAL:
                        raise ValueError("Artwork exceeds the handoff size limit.")
                    added_art["grid/" + stem + ".png"] = data
        identity = os.fstat(parent)
        receipt = {"schema": 1, "steam_userdata_account": user,
                   "config_directory_identity": [identity.st_dev, identity.st_ino],
                   "original_vdf_sha256": _dig(original), "proposed_vdf_sha256": _dig(merged),
                   "new_shortcut_ids": new_ids, "already_present_count": len(summary["already_present"]),
                   "art_sha256": {name: _dig(data) for name, data in added_art.items()},
                   "art_already_occupied": blocked_art}
        return receipt, original, merged, added_art


def archive(plan):
    receipt, original, merged, art = plan
    fixed_date = (1980, 1, 1, 0, 0, 0)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        def put(name, data):
            item = zipfile.ZipInfo(name, fixed_date)
            item.create_system = 3
            item.external_attr = 0o100600 << 16
            bundle.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
        put("plan.json", (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode())
        if receipt["new_shortcut_ids"]:
            put("original.shortcuts.vdf", original)
            put("proposed.shortcuts.vdf", merged)
            for name, data in art.items():
                put("proposed/" + name, data)
    return result.getvalue()


def write_handoff(output, steam_root, data):
    """Publish a private standalone ZIP without ever overwriting a destination."""
    output = Path(output)
    if (not output.is_absolute() or output.suffix != ".zip" or ".." in output.parts
            or output.is_relative_to(Path(steam_root))):
        raise ValueError("Choose a new absolute ZIP outside the selected Steam root.")
    with ExitStack() as stack:
        target = _path_folders(stack, output.parent)
        temp = ".romarr-deck-" + secrets.token_hex(16)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=target)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temp, output.name, src_dir_fd=target, dst_dir_fd=target,
                    follow_symlinks=False)
        finally:
            os.unlink(temp, dir_fd=target)


def verify_handoff(source, expected_sha256, current_plan):
    """Reject an altered bundle or one whose account/input state no longer matches."""
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("An exact approved handoff SHA-256 is required.")
    source = Path(source)
    with ExitStack() as stack:
        parent = _path_folders(stack, source.parent)
        raw = _read(parent, source.name, ARCHIVE_LIMIT)
    if _dig(raw) != expected_sha256:
        raise ValueError("Handoff digest mismatch; obtain and approve a fresh export.")
    with zipfile.ZipFile(io.BytesIO(raw)) as offered, zipfile.ZipFile(
            io.BytesIO(archive(current_plan))) as expected:
        # Validate names, sizes and bounded expected bytes before reading any
        # incoming member. No archive entry is ever extracted to filesystem.
        current = {entry.filename: entry for entry in expected.infolist()}
        supplied = offered.infolist()
        if len(supplied) != len(current) or {entry.filename for entry in supplied} != set(current):
            raise ValueError("Handoff no longer matches the current Steam plan.")
        for entry in supplied:
            target = current[entry.filename]
            if entry.file_size != target.file_size or offered.read(entry) != expected.read(target):
                raise ValueError("Handoff no longer matches the current Steam plan.")
    return {"verified_handoff_sha256": expected_sha256, **current_plan[0]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export_zip", type=Path)
    parser.add_argument("--steam-root", required=True, type=Path)
    parser.add_argument("--account", required=True)
    parser.add_argument("--art-folder", type=Path)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--handoff", type=Path, help="new private ZIP outside Steam; omit for preview only")
    output.add_argument("--verify-handoff", type=Path, help="existing approved handoff ZIP; read only")
    parser.add_argument("--handoff-sha256", help="required with --verify-handoff")
    args = parser.parse_args(argv)
    if bool(args.verify_handoff) != bool(args.handoff_sha256):
        parser.error("--verify-handoff and --handoff-sha256 must be used together")
    try:
        plan = build_plan(args.steam_root, args.account, shortcuts.read_manifest(args.export_zip),
                          args.art_folder)
        result = plan[0]
        if args.handoff:
            data = archive(plan)
            write_handoff(args.handoff, args.steam_root, data)
            result = {"handoff_sha256": _dig(data), **result}
        if args.verify_handoff:
            result = verify_handoff(args.verify_handoff, args.handoff_sha256, plan)
        # CLI cannot install, write artwork in Steam, or restart Steam.
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
        print("Steam Deck preview rejected; no Steam files were changed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
