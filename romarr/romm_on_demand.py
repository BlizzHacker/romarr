"""Trusted-host opt-in for RomM-On-Demand ABI 1, not a ROM Hub worker."""
from __future__ import annotations

import argparse
import ctypes as C
import getpass
import hashlib
import json
import os
import stat
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

MAX_ROM = 256 * 1024**2
MAX_CATALOG = 16 * 1024**2
CHUNK = 1024**2
PLATFORMS = {"nes": ".nes", "snes": ".sfc", "gb": ".gb", "gbc": ".gbc", "gba": ".gba"}


class OnDemandError(RuntimeError):
    pass


def _uint(value):
    if type(value) is not int or not 0 < value < 2**64:
        raise OnDemandError("Invalid RomM identifier or size")
    return value


def select_file(rows, rom_id, file_id, platform):
    """Bind one requested file to the explicitly selected game and platform."""
    _uint(rom_id)
    _uint(file_id)
    extension = PLATFORMS.get(platform)
    if not extension:
        raise OnDemandError("Unsupported on-demand platform")
    matches = [r for r in rows if isinstance(r, dict) and r.get("file_id") == file_id]
    if len(matches) != 1:
        raise OnDemandError("The selected RomM file is not uniquely available")
    row = matches[0]
    _uint(row["file_id"])
    if _uint(row.get("rom_id")) != rom_id or row.get("platform_slug") != platform:
        raise OnDemandError("The selected file does not belong to this game and platform")
    if sum(isinstance(r, dict) and r.get("rom_id") == rom_id for r in rows) != 1:
        raise OnDemandError("Multi-file games are not supported")
    size = _uint(row.get("size_bytes"))
    if size > MAX_ROM or Path(str(row.get("filename", ""))).suffix.casefold() != extension:
        raise OnDemandError("Unsupported file type or size for on-demand play")
    return extension, size


def _stage(engine, approved, file_id, directory):
    extension, size = approved
    # Never use a server-supplied filename as a filesystem path.
    target = directory / ("game" + extension)
    with target.open("xb") as output:
        handle = engine.open(file_id)
        try:
            offset = 0
            while offset < size:
                wanted = min(CHUNK, size - offset)
                data = engine.read(handle, offset, wanted)
                if not isinstance(data, bytes) or not 0 < len(data) <= wanted:
                    raise OnDemandError("The RomM file ended early or returned an invalid read")
                output.write(data)
                offset += len(data)
        finally:
            engine.close(handle)
    return target


class NativeEngine:
    def __init__(self, library, digest, directory, platform):
        path = Path(library)
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise OnDemandError("Use an absolute path to an operator-approved native library")
        if not re.fullmatch("[0-9a-fA-F]{64}", digest or ""):
            raise OnDemandError("An approved native-library SHA-256 is required")
        if sys.platform != "linux":
            raise OnDemandError("Native RomM-on-Demand preview currently supports Linux hosts only")
        if any(os.environ.get(key) for key in ("LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT")):
            raise OnDemandError("Start ROMarr without custom native-loader overrides")
        # The supplied library and directories must be controlled by the
        # current owner or root. Load exactly the inode we hash, not the
        # original pathname a second time. System dependencies must be
        # installed through trusted operator-controlled loader paths.
        uid = os.geteuid()
        for parent in path.parents:
            st = parent.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, uid) or st.st_mode & 0o022:
                raise OnDemandError("Native library directories must be owner-controlled")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as source:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, uid) or st.st_mode & 0o022:
                raise OnDemandError("Native library must be an owner-controlled file")
            if hashlib.file_digest(source, "sha256").hexdigest() != digest.lower():
                raise OnDemandError("Native library checksum mismatch")
            self.api = C.CDLL(f"/proc/self/fd/{fd}")
        p, u, z = C.c_void_p, C.c_uint64, C.c_size_t
        signatures = {
            "romm_abi_version": (C.c_uint32, []),
            "romm_engine_create": (C.c_int32, [C.c_char_p, C.c_char_p, C.POINTER(p)]),
            "romm_engine_destroy": (None, [p]),
            "romm_engine_set_settings": (C.c_int32, [p, C.c_char_p]),
            "romm_engine_configure_session": (C.c_int32, [p, C.c_char_p, C.c_char_p, C.c_char_p, C.c_int]),
            "romm_engine_connect": (C.c_int32, [p, C.c_int]),
            "romm_engine_list_files": (C.c_int32, [p, p, z, C.POINTER(z)]),
            "romm_engine_open_file": (C.c_int32, [p, u, C.POINTER(u)]),
            "romm_engine_read_at": (C.c_int32, [p, u, u, p, z, C.POINTER(z)]),
            "romm_engine_close_file": (C.c_int32, [p, u]),
        }
        for name, (result, args) in signatures.items():
            fn = getattr(self.api, name)
            fn.restype, fn.argtypes = result, args
        if self.api.romm_abi_version() != 1:
            raise OnDemandError("RomM-On-Demand ABI 1 is required")
        self.engine = p()
        self._check(self.api.romm_engine_create(str(directory).encode("utf-8"),
                                                json.dumps([platform]).encode(), C.byref(self.engine)))

    @staticmethod
    def _check(code):
        if code:
            raise OnDemandError(f"RomM-On-Demand operation failed (result {code})")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.api.romm_engine_destroy(self.engine)

    def connect(self, server, username, password):
        cache = {"cache": {"max_size_mib": 32, "read_ahead": {"enabled": False},
                           "progressive": {"enabled": False}}}
        self._check(self.api.romm_engine_set_settings(self.engine, json.dumps(cache).encode()))
        self._check(self.api.romm_engine_configure_session(
            self.engine, server.encode(), username.encode(), password.encode(), 0))
        self._check(self.api.romm_engine_connect(self.engine, 1))

    def files(self):
        required = C.c_size_t()
        result = self.api.romm_engine_list_files(self.engine, None, 0, C.byref(required))
        if result not in (0, 12) or not 0 < required.value <= MAX_CATALOG:
            raise OnDemandError("RomM catalogue is too large or unavailable")
        buffer = C.create_string_buffer(required.value)
        self._check(self.api.romm_engine_list_files(self.engine, buffer, len(buffer), C.byref(required)))
        rows = json.loads(buffer.value)
        if not isinstance(rows, list):
            raise OnDemandError("Unexpected RomM file catalogue")
        return rows

    def open(self, file_id):
        handle = C.c_uint64()
        self._check(self.api.romm_engine_open_file(self.engine, file_id, C.byref(handle)))
        return handle.value

    def read(self, handle, offset, wanted):
        buffer = C.create_string_buffer(wanted)
        count = C.c_size_t()
        self._check(self.api.romm_engine_read_at(self.engine, handle, offset, buffer, wanted, C.byref(count)))
        if count.value > wanted:
            raise OnDemandError("RomM engine reported an invalid read size")
        return buffer.raw[:count.value]

    def close(self, handle):
        self._check(self.api.romm_engine_close_file(self.engine, handle))


def _origin(target):
    # Only a trusted HTTPS origin: no path-prefix or hidden credential/URL bits.
    if any(ord(ch) < 33 for ch in target) or chr(92) in target or "%" in target:
        raise OnDemandError("Use an HTTPS RomM origin without a path")
    url = urlsplit(target)
    if (url.scheme != "https" or not url.hostname or not url.hostname.isascii()
            or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path not in ("", "/")
            or url.port == 0):
        raise OnDemandError("Use an HTTPS RomM origin without a path or credentials")
    return url.geturl()


def pick_file(rows, platform, query, *, prompt=input, output=print):
    """Show eligible single-file games without running catalogue-provided actions."""
    if not isinstance(rows, list):
        raise OnDemandError("Unexpected RomM file catalogue")
    query = query.casefold()
    counts = {}
    games = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        file_id, rom_id = row.get("file_id"), row.get("rom_id")
        if type(file_id) is int:
            counts[file_id] = counts.get(file_id, 0) + 1
        if type(rom_id) is int:
            games[rom_id] = games.get(rom_id, 0) + 1
    choices = []
    for row in rows:
        if not isinstance(row, dict) or row.get("platform_slug") != platform:
            continue
        name = str(row.get("filename") or "")
        file_id, rom_id = row.get("file_id"), row.get("rom_id")
        if (type(file_id) is not int or type(rom_id) is not int or
                counts[file_id] != 1 or games[rom_id] != 1 or query not in name.casefold()):
            continue
        try:
            select_file([row], rom_id, file_id, platform)
        except OnDemandError:
            continue
        # No escape sequences or control characters in operator terminal output.
        label = "".join(ch for ch in name if ch.isprintable())[:150]
        choices.append((rom_id, file_id, label))
        if len(choices) > 50:
            raise OnDemandError("Too many matches. Narrow the file name with --filter")
    if not choices:
        raise OnDemandError("No supported single-file games match this platform and filter")
    for index, (_, _, label) in enumerate(choices, 1):
        output(f"{index}. {label}")
    selected = prompt("Choose a game number (Enter cancels): ").strip()
    if not selected:
        return None
    if not re.fullmatch(r"[0-9]{1,2}", selected) or not 1 <= int(selected) <= len(choices):
        raise OnDemandError("Invalid game selection")
    return choices[int(selected) - 1][:2]


def play(runtime, approved_engine, *, target, username, password, platform,
         rom_id=None, file_id=None, query="", chooser=pick_file, on_launch=None):
    """User-selected local launch after a private, bounded cache fill."""
    target = _origin(target)
    if not username or not password or chr(0) in username or chr(0) in password:
        raise OnDemandError("Interactive RomM credentials are required")
    if platform not in PLATFORMS:
        raise OnDemandError("Unsupported on-demand platform")
    if rom_id is None and file_id is not None:
        raise OnDemandError("The RomM game identifier is missing")
    # RuntimeSetupManager only launches files under its own data directory.
    with TemporaryDirectory(prefix="romm-demand-", dir=runtime.data_dir) as scratch:
        directory = Path(scratch)
        engine_dir = directory / "engine"
        engine_dir.mkdir(mode=0o700)
        with approved_engine(engine_dir, platform) as engine:
            engine.connect(target, username, password)
            rows = engine.files()
            if rom_id is not None and file_id is None:
                selected = [r for r in rows if isinstance(r, dict) and r.get("rom_id") == rom_id]
                if len(selected) != 1:
                    raise OnDemandError("The selected game must have exactly one available file")
                file_id = selected[0].get("file_id")
            if rom_id is None:
                selection = chooser(rows, platform, query)
                if selection is None:
                    return 0
                rom_id, file_id = selection
            approved = select_file(rows, rom_id, file_id, platform)
            path = _stage(engine, approved, file_id, directory)
        processes = []

        def observe(proc):
            processes.append(proc)
            if on_launch is not None:
                on_launch(proc)

        # Do not inherit ROMarr, Hub, or plugin server credentials into the
        # emulator, even when individual secret names differ by integration.
        desktop_env = {"HOME", "PATH", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                       "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "LANG", "LC_ALL", "TERM",
                       "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "SDL_VIDEODRIVER"}
        runtime.launch_game(platform, path, on_launch=observe, launch_env={
            key: value for key, value in os.environ.items() if key in desktop_env
        })
        if not processes:
            raise OnDemandError("The local launcher did not return a running process")
        # Keep staged bytes until the configured emulator process exits.
        try:
            return processes[0].wait()
        except KeyboardInterrupt:
            processes[0].wait()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cache and play an owned single-file RomM game on this host.")
    parser.add_argument("--library", required=True, help="Absolute path to an operator-built and trusted ABI 1 library")
    parser.add_argument("--sha256", required=True, help="Independently approved native-library SHA-256")
    parser.add_argument("--data-dir", required=True, type=Path, help="Existing ROMarr data directory on the playing host")
    parser.add_argument("--server", required=True, help="Trusted HTTPS RomM origin")
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--rom-id", type=int, help="Use with --file-id to skip the picker")
    parser.add_argument("--file-id", type=int, help="Use with --rom-id to skip the picker")
    parser.add_argument("--filter", default="", help="Show file names containing this text")
    args = parser.parse_args(argv)
    if (args.rom_id is None) != (args.file_id is None):
        parser.error("Specify both --rom-id and --file-id, or omit both")
    try:
        args.server = _origin(args.server)
    except (ValueError, OnDemandError):
        parser.error("Use a trusted HTTPS RomM origin, e.g. https://romm.example.com")
    if not sys.stdin.isatty():
        parser.error("An interactive terminal is required for RomM credentials")
    from .runtime_setup import RuntimeSetupManager
    try:
        return play(RuntimeSetupManager(args.data_dir),
                    lambda path, platform: NativeEngine(args.library, args.sha256, path, platform),
                    target=args.server, username=input("RomM username: "),
                    password=getpass.getpass("RomM password: "), rom_id=args.rom_id,
                    file_id=args.file_id, platform=args.platform, query=args.filter)
    except (OnDemandError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}" if isinstance(exc, OnDemandError) else
                    "RomM-on-Demand or the local emulator could not start. Check your setup.\n")


if __name__ == "__main__":
    raise SystemExit(main())
