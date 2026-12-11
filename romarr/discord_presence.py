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
from pathlib import Path

log = logging.getLogger(__name__)

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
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
    return [str(Path(base, sub, f"discord-ipc-{i}"))
            for base in bases for sub in subs for i in range(10)]


class _Channel:
    """A connected IPC endpoint with read and write."""

    def __init__(self, path: str):
        self.path = path
        if path.startswith("\\\\.\\pipe\\"):
            self._fh = open(path, "r+b", buffering=0)  # noqa: SIM115 - kept open
            self._sock = None
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            sock.connect(path)
            self._sock, self._fh = sock, None

    def write(self, data: bytes) -> None:
        if self._sock is not None:
            self._sock.sendall(data)
        else:
            self._fh.write(data)

    def read(self, size: int) -> bytes:
        out = b""
        while len(out) < size:
            chunk = self._sock.recv(size - len(out)) if self._sock is not None \
                else self._fh.read(size - len(out))
            if not chunk:
                raise ConnectionError("Discord closed the IPC channel")
            out += chunk
        return out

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
            _read_frame(channel)
            return channel
        except (OSError, ValueError, ConnectionError):
            channel.close()
    return None


def _read_frame(channel) -> tuple[int, dict]:
    opcode, length = decode_header(channel.read(8))
    body = channel.read(length) if length else b"{}"
    try:
        return opcode, json.loads(body)
    except ValueError:
        return opcode, {}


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
                _read_frame(channel)
                return True
            except (OSError, ValueError, ConnectionError):
                self._close()
        return False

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
    """Called after ROMarr starts an emulator here; shows presence if enabled."""
    if not settings.get("discord_presence_enabled"):
        return False
    client_id = str(settings.get("discord_presence_client_id") or "").strip()
    if not client_id.isdigit():
        return False
    try:
        return _PRESENCE.start(client_id, title, platform, process)
    except Exception as err:  # noqa: BLE001 - presence must never break a launch
        log.debug("Discord presence failed: %s", type(err).__name__)
        return False
