"""Discord Rich Presence for games ROMarr launches on this computer.

Playnite, Heroic and RetroArch show "Playing Chrono Trigger" on Discord. Discord
exposes that through a local IPC channel: a Unix socket named
``discord-ipc-N`` in the runtime folder on Linux and macOS, and a named pipe
``\\\\.\\pipe\\discord-ipc-N`` on Windows. A frame is an 8-byte header
(opcode, length, both little-endian u32) followed by JSON.

So when ROMarr starts an emulator on the same machine as the Discord app, it
sends HANDSHAKE then SET_ACTIVITY, and clears the activity when the emulator
exits. It is off by default and uses the user's own Discord application ID
(created in Discord's developer portal), because presence is shown under that
application's name.

Anything that is not a desktop with Discord running (Docker, a NAS, Android)
simply finds no socket and does nothing. Presence never blocks or fails a
launch.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import uuid
from pathlib import PurePosixPath

log = logging.getLogger(__name__)

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4
IO_TIMEOUT = 2.0
MAX_FRAME = 64 * 1024


def encode_frame(opcode: int, payload: dict) -> bytes:
    """One IPC frame: opcode and length as little-endian u32, then JSON."""
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return struct.pack("<II", opcode, len(data)) + data


def decode_header(header: bytes) -> tuple[int, int]:
    if len(header) != 8:
        raise ValueError("short IPC header")
    opcode, length = struct.unpack("<II", header)
    if length > MAX_FRAME:
        raise ValueError("IPC frame too large")
    return opcode, length


def ipc_paths(environ=None, platform: str | None = None) -> list[str]:
    """Where Discord's IPC endpoints live on this OS, in the order to try."""
    env = os.environ if environ is None else environ
    platform = platform or sys.platform
    if platform.startswith("win"):
        return [rf"\\.\pipe\discord-ipc-{i}" for i in range(10)]
    bases = []
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"):
        value = env.get(key)
        if value and value not in bases:
            bases.append(value)
    # The system temp folder (/tmp on Linux) is where Discord falls back to.
    if tempfile.gettempdir() not in bases:
        bases.append(tempfile.gettempdir())
    # Flatpak and Snap builds of Discord put the socket in a sub-folder.
    subs = ["", "app/com.discordapp.Discord", "snap.discord"]
    return [str(PurePosixPath(base, sub, f"discord-ipc-{i}"))
            for base in bases for sub in subs for i in range(10)]


def _wait_pipe_bytes(available, deadline, *, clock=time.monotonic, sleep=time.sleep) -> int:
    """Wait for bytes without entering a blocking Windows pipe read."""
    while (remaining := deadline - clock()) > 0:
        count = available()
        if count:
            return count
        sleep(min(0.02, remaining))
    raise TimeoutError("Discord IPC read timed out")


def _pipe_bytes_available(fh):
    """Poll the synchronous pipe without consuming any bytes."""
    import ctypes
    from ctypes import wintypes
    from msvcrt import get_osfhandle

    handle = wintypes.HANDLE(get_osfhandle(fh.fileno()))
    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    peek.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                     ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
    peek.restype = wintypes.BOOL

    def available() -> int:
        count = wintypes.DWORD()
        if not peek(handle, None, 0, None, ctypes.byref(count), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return count.value

    return available


class _Channel:
    """A connected IPC endpoint with read and write."""

    def __init__(self, path: str):
        self.path = path
        if path.startswith("\\\\.\\pipe\\"):
            self._fh = open(path, "r+b", buffering=0)  # noqa: SIM115 - kept open
            self._sock = None
            try:
                self._pipe_available = _pipe_bytes_available(self._fh)
            except Exception:
                self._fh.close()
                raise
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(IO_TIMEOUT)
            try:
                sock.connect(path)
            except OSError:
                sock.close()
                raise
            self._sock, self._fh = sock, None

    def write(self, data: bytes) -> None:
        if self._sock is not None:
            self._sock.settimeout(IO_TIMEOUT)
            self._sock.sendall(data)
        elif self._fh.write(data) != len(data):
            raise ConnectionError("Discord IPC write was incomplete")

    def read(self, size: int) -> bytes:
        deadline = time.monotonic() + IO_TIMEOUT
        out = bytearray()
        while len(out) < size:
            left = size - len(out)
            if self._sock is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Discord IPC read timed out")
                self._sock.settimeout(remaining)
                chunk = self._sock.recv(left)
            else:
                count = _wait_pipe_bytes(self._pipe_available, deadline)
                chunk = self._fh.read(min(left, count))
            if not chunk:
                raise ConnectionError("Discord closed the IPC channel")
            out.extend(chunk)
        return bytes(out)

    def close(self) -> None:
        for thing in (self._sock, self._fh):
            if thing is not None:
                try:
                    thing.close()
                except OSError:
                    pass


def connect(client_id: str, *, paths=None, opener=_Channel):
    """Open and handshake the first Discord IPC endpoint that answers, or None."""
    if not str(client_id or "").isdigit():
        return None
    if not hasattr(socket, "AF_UNIX") and not sys.platform.startswith("win"):
        return None
    for path in paths if paths is not None else ipc_paths():
        if not path.startswith("\\\\.\\pipe\\") and not os.path.exists(path):
            continue
        try:
            channel = opener(path)
        except OSError:
            continue
        try:
            channel.write(encode_frame(OP_HANDSHAKE, {"v": 1, "client_id": str(client_id)}))
            _await_reply(channel)
            return channel
        except (OSError, ValueError):
            channel.close()
    return None


class ReplyRejected(ValueError):
    """The Discord desktop client rejected the request."""


def _await_reply(channel, *, nonce: str | None = None) -> None:
    """Wait for READY or the matching SET_ACTIVITY acknowledgement."""
    deadline = time.monotonic() + IO_TIMEOUT
    for _ in range(16):
        if time.monotonic() >= deadline:
            break
        opcode, length = decode_header(channel.read(8))
        body = channel.read(length) if length else b""
        if opcode == OP_CLOSE:
            raise ConnectionError("Discord closed the IPC connection")
        if opcode == OP_PING:
            channel.write(struct.pack("<II", OP_PONG, len(body)) + body)
            continue
        if opcode == OP_PONG:
            continue
        if opcode != OP_FRAME:
            raise ValueError("Unexpected Discord IPC opcode")
        reply = json.loads(body)
        if not isinstance(reply, dict):
            raise ValueError("Invalid Discord IPC response")
        if nonce is None:
            if reply.get("evt") == "ERROR":
                raise ReplyRejected("Discord rejected the handshake")
            if reply.get("cmd") == "DISPATCH" and reply.get("evt") == "READY":
                return
        elif reply.get("nonce") == nonce:
            if reply.get("evt") == "ERROR":
                raise ReplyRejected("Discord rejected the presence update")
            if reply.get("cmd") == "SET_ACTIVITY":
                return
    raise TimeoutError("Discord IPC acknowledgement timed out")


def activity_payload(title: str, platform: str, started: float, *, pid: int | None = None) -> dict:
    """The SET_ACTIVITY command for one game."""
    activity = {
        "details": str(title or "A game")[:128],
        "state": f"on {platform}"[:128] if platform else "via ROMarr",
        "timestamps": {"start": int(started)},
        "assets": {"large_text": "Launched from ROMarr"},
    }
    return {"cmd": "SET_ACTIVITY", "nonce": uuid.uuid4().hex,
            "args": {"pid": int(pid or os.getpid()), "activity": activity}}


def clear_payload(pid: int | None = None) -> dict:
    return {"cmd": "SET_ACTIVITY", "nonce": uuid.uuid4().hex,
            "args": {"pid": int(pid or os.getpid())}}


class Presence:
    """Shows one game at a time, and clears it when the emulator exits."""

    def __init__(self, *, connector=connect, clock=time.time):
        self._connector = connector
        self._clock = clock
        self._lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: tuple | None = None
        self._working = False
        self._channel = None
        self._client_id = ""
        self._generation = 0
        self.current: dict = {}

    def _channel_for(self, client_id: str):
        if self._channel is not None and self._client_id == client_id:
            return self._channel
        self._close()
        self._channel = self._connector(client_id)
        self._client_id = client_id if self._channel is not None else ""
        return self._channel

    def _close(self) -> None:
        if self._channel is not None:
            try:
                self._channel.close()
            except OSError:
                pass
        self._channel = None
        self._client_id = ""

    def _send(self, client_id: str, payload: dict) -> bool:
        for _ in (1, 2):  # once more on a fresh connection if Discord restarted
            channel = self._channel_for(client_id)
            if channel is None:
                return False
            try:
                channel.write(encode_frame(OP_FRAME, payload))
                _await_reply(channel, nonce=payload["nonce"])
                return True
            except ReplyRejected:
                self._close()
                return False
            except (OSError, ValueError):
                self._close()
        return False

    def submit(self, client_id: str, title: str, platform: str, process=None) -> None:
        """Queue the latest launch; a slow Discord client never holds up a game."""
        with self._pending_lock:
            self._pending = (client_id, title, platform, process)
            if self._working:
                return
            self._working = True
            try:
                threading.Thread(target=self._drain, name="discord-presence-io", daemon=True).start()
            except RuntimeError:
                self._working = False
                self._pending = None
                raise

    def _drain(self) -> None:
        while True:
            with self._pending_lock:
                job, self._pending = self._pending, None
                if job is None:
                    self._working = False
                    return
            try:
                self.start(*job)
            except Exception as err:  # noqa: BLE001 - only the optional worker fails
                log.debug("Discord presence failed: %s", type(err).__name__)

    def start(self, client_id: str, title: str, platform: str, process=None) -> bool:
        """Show the game; when `process` is given, clear it once it exits."""
        started = self._clock()
        with self._lock:
            self._generation += 1
            generation = self._generation
            shown = self._send(client_id, activity_payload(title, platform, started))
            self.current = ({"title": title, "platform": platform, "started": started}
                            if shown else {})
        if shown and process is not None and hasattr(process, "wait"):
            threading.Thread(target=self._clear_after, args=(client_id, process, generation),
                             name="discord-presence", daemon=True).start()
        return shown

    def _clear_after(self, client_id: str, process, generation: int) -> None:
        try:
            process.wait()
        except Exception:  # noqa: BLE001 - a vanished process still means "done"
            pass
        with self._lock:
            if generation == self._generation:
                self._send(client_id, clear_payload())
                self.current = {}

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            if self._channel is not None:
                self._send(self._client_id, clear_payload())
            self.current = {}

    def status(self) -> dict:
        return {"connected": self._channel is not None, "showing": dict(self.current)}


_PRESENCE = Presence()


def presence() -> Presence:
    return _PRESENCE


def on_launch(settings: dict, title: str, platform: str, process) -> bool:
    """Queue Discord presence after an emulator starts; return whether queued."""
    if not settings.get("discord_presence_enabled"):
        return False
    client_id = str(settings.get("discord_presence_client_id") or "").strip()
    if not client_id.isdigit():
        return False
    try:
        _PRESENCE.submit(client_id, title, platform, process)
        return True
    except Exception as err:  # noqa: BLE001 - presence must never break a launch
        log.debug("Discord presence failed: %s", type(err).__name__)
        return False
