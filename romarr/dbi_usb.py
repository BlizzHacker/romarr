"""Install Switch games over USB with DBI, served straight from ROMarr.

DBI, the Switch homebrew installer, can install from a computer over USB:
on the Switch, choose "Install title from DBIbackend", and the computer
answers with a list of files and then streams the byte ranges DBI asks for.
This module is that computer side, so the NSP, NSZ, XCI and XCZ files ROMarr
already manages can be installed without copying them anywhere first.

The protocol (documented by the Unlicense open-dbi project) is small. Every
message starts with a 16-byte little-endian header ``<4sIII``: the magic
``DBI0``, a command type (0 request, 1 response, 2 ack), a command id
(0 exit, 2 file range, 3 list) and a data size.

- LIST: DBI asks; ROMarr answers with the size of a newline-separated list of
  file names, DBI acks, ROMarr sends the list.
- FILE_RANGE: DBI asks; ROMarr acks; DBI sends ``<IQI`` (range size, offset,
  name length) and the name; ROMarr answers with the range size, DBI acks,
  ROMarr streams the bytes in 1 MiB pieces.
- EXIT: ROMarr answers and the session ends.

Only the files the operator picked are listed, and a range request for any
other name is refused, so the Switch can never read past that list. USB
access needs ``pyusb`` and libusb on the machine the Switch is plugged into
(a desktop, or a NAS/Docker host with the USB device passed through). Android
and hosts without them report what is missing instead of failing.
"""

from __future__ import annotations

import importlib
import logging
import struct
import threading
from pathlib import Path

log = logging.getLogger(__name__)

MAGIC = b"DBI0"
HEADER = struct.Struct("<4sIII")
RANGE = struct.Struct("<IQI")

CMD_EXIT = 0
CMD_LIST_OLD = 1
CMD_FILE_RANGE = 2
CMD_LIST = 3

TYPE_REQUEST = 0
TYPE_RESPONSE = 1
TYPE_ACK = 2

CHUNK = 0x100000
SWITCH_VENDOR = 0x057E
SWITCH_PRODUCT = 0x3000
EXTENSIONS = (".nsp", ".nsz", ".xci", ".xcz")
MAX_NAME = 4096


class DbiError(RuntimeError):
    """The session cannot continue."""


def header(cmd_type: int, cmd_id: int, size: int = 0) -> bytes:
    return HEADER.pack(MAGIC, cmd_type, cmd_id, size)


def parse_header(data: bytes) -> tuple[int, int, int] | None:
    """(type, id, size), or None for anything that is not a DBI0 header."""
    if len(data) < HEADER.size:
        return None
    magic, cmd_type, cmd_id, size = HEADER.unpack(bytes(data[:HEADER.size]))
    if magic != MAGIC:
        return None
    return cmd_type, cmd_id, size


class FileSet:
    """The files the Switch may see, by the bare name DBI asks for."""

    def __init__(self, paths):
        self._by_name: dict[str, Path] = {}
        for raw in paths:
            path = Path(raw)
            if path.suffix.lower() in EXTENSIONS and path.is_file():
                # Duplicate names collide in DBI too; the last one wins there.
                self._by_name[path.name] = path

    @property
    def names(self) -> list[str]:
        return sorted(self._by_name)

    def listing(self) -> bytes:
        return "".join(name + "\n" for name in self.names).encode("utf-8")

    def path(self, name: str) -> Path:
        found = self._by_name.get(name)
        if found is None:
            raise DbiError(f"DBI asked for a file that is not offered: {name[:80]!r}")
        return found


class Session:
    """One DBI conversation over any transport with read(n) and write(bytes)."""

    def __init__(self, transport, files: FileSet, *, on_progress=None):
        self._io = transport
        self._files = files
        self._progress = on_progress or (lambda **_: None)
        self.sent_bytes = 0
        self.stopped = threading.Event()

    def _read_exact(self, size: int) -> bytes:
        out = bytearray()
        while len(out) < size:
            chunk = self._io.read(size - len(out))
            if not chunk:
                raise DbiError("the Switch disconnected")
            out += chunk
        return bytes(out)

    def _expect_ack(self) -> None:
        parsed = parse_header(self._read_exact(HEADER.size))
        if parsed is None or parsed[0] != TYPE_ACK:
            raise DbiError("the Switch did not acknowledge")

    def serve(self) -> str:
        """Answer DBI until it says exit or `stopped` is set; returns why it ended."""
        while not self.stopped.is_set():
            data = self._io.read(HEADER.size)
            if not data:
                continue  # a read timeout: poll again so stop stays responsive
            parsed = parse_header(data)
            if parsed is None:
                continue  # DBI ignores frames without the magic, and so do we
            cmd_type, cmd_id, size = parsed
            if cmd_type != TYPE_REQUEST:
                continue
            if cmd_id == CMD_EXIT:
                self._io.write(header(TYPE_RESPONSE, CMD_EXIT))
                return "the Switch ended the session"
            if cmd_id == CMD_LIST:
                self._list()
            elif cmd_id == CMD_FILE_RANGE:
                self._file_range(size)
            else:
                log.debug("ignoring DBI command %s", cmd_id)
        return "stopped from ROMarr"

    def _list(self) -> None:
        payload = self._files.listing()
        self._io.write(header(TYPE_RESPONSE, CMD_LIST, len(payload)))
        if payload:
            self._expect_ack()
            self._io.write(payload)

    def _file_range(self, size: int) -> None:
        self._io.write(header(TYPE_ACK, CMD_FILE_RANGE, size))
        if size < RANGE.size or size > RANGE.size + MAX_NAME:
            raise DbiError("malformed file range request")
        body = self._read_exact(size)
        range_size, offset, name_len = RANGE.unpack(body[:RANGE.size])
        if name_len > size - RANGE.size:
            raise DbiError("malformed file name in range request")
        name = body[RANGE.size:RANGE.size + name_len].decode("utf-8", "replace")
        path = self._files.path(name)
        total = path.stat().st_size
        if offset > total or range_size > total - offset:
            raise DbiError("DBI asked for bytes past the end of the file")
        self._io.write(header(TYPE_RESPONSE, CMD_FILE_RANGE, range_size))
        self._expect_ack()
        with path.open("rb") as fh:
            fh.seek(offset)
            left = range_size
            while left:
                chunk = fh.read(min(CHUNK, left))
                if not chunk:
                    raise DbiError("the file got shorter while it was being sent")
                self._io.write(chunk)
                left -= len(chunk)
                self.sent_bytes += len(chunk)
        self._progress(name=name, offset=offset + range_size, total=total)


class UsbTransport:
    """The Switch's bulk endpoints, through pyusb."""

    def __init__(self, usb_core, usb_util, *, timeout_ms: int = 1000):
        dev = usb_core.find(idVendor=SWITCH_VENDOR, idProduct=SWITCH_PRODUCT)
        if dev is None:
            raise DbiError("no Switch found on USB: plug it in and start DBI's "
                           "\"Install title from DBIbackend\"")
        dev.reset()
        dev.set_configuration()
        intf = dev.get_active_configuration()[(0, 0)]
        match = usb_util.endpoint_direction
        self._out = usb_util.find_descriptor(
            intf, custom_match=lambda e: match(e.bEndpointAddress) == usb_util.ENDPOINT_OUT)
        self._in = usb_util.find_descriptor(
            intf, custom_match=lambda e: match(e.bEndpointAddress) == usb_util.ENDPOINT_IN)
        if self._out is None or self._in is None:
            raise DbiError("the Switch's USB endpoints were not found")
        self._timeout = timeout_ms
        self._usb_core = usb_core

    def read(self, size: int) -> bytes:
        try:
            return bytes(self._in.read(size, timeout=self._timeout))
        except self._usb_core.USBTimeoutError:
            return b""

    def write(self, data: bytes) -> None:
        self._out.write(data, timeout=0)


def usb_available() -> tuple[bool, str]:
    """Whether pyusb and a libusb backend are installed here."""
    try:
        core = importlib.import_module("usb.core")
    except ImportError:
        return False, ("USB installs need pyusb and libusb on the machine the Switch "
                       "is plugged into: `pip install pyusb`, plus libusb from your OS")
    try:
        core.find(idVendor=SWITCH_VENDOR, idProduct=SWITCH_PRODUCT)
    except Exception as err:  # noqa: BLE001 - NoBackendError and friends
        return False, f"pyusb is installed but has no USB backend ({type(err).__name__}): install libusb"
    return True, ""


class DbiServer:
    """At most one running session, controlled from the Switch page."""

    def __init__(self, *, transport_factory=None):
        self._lock = threading.Lock()
        self._thread = None
        self._session: Session | None = None
        self._factory = transport_factory
        self.state = {"running": False, "files": [], "message": "", "sent_bytes": 0,
                      "current": {}}

    def _transport(self):
        if self._factory is not None:
            return self._factory()
        core = importlib.import_module("usb.core")
        util = importlib.import_module("usb.util")
        return UsbTransport(core, util)

    def status(self) -> dict:
        ok, why = usb_available() if self._factory is None else (True, "")
        out = dict(self.state)
        if self._session is not None:
            out["sent_bytes"] = self._session.sent_bytes
        out.update({"usb_ready": ok, "usb_message": why})
        return out

    def start(self, paths) -> dict:
        files = FileSet(paths)
        if not files.names:
            raise ValueError("pick at least one NSP, NSZ, XCI or XCZ file to offer")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ValueError("a DBI session is already running")
            transport = self._transport()
            self._session = Session(transport, files, on_progress=self._progress)
            self.state = {"running": True, "files": files.names, "message":
                          "Waiting for DBI on the Switch", "sent_bytes": 0, "current": {}}
            self._thread = threading.Thread(target=self._run, name="dbi-usb", daemon=True)
            self._thread.start()
        return self.status()

    def _progress(self, **info) -> None:
        self.state["current"] = info
        self.state["message"] = f"Sending {info.get('name', '')}"

    def _run(self) -> None:
        session = self._session
        try:
            why = session.serve()
        except DbiError as err:
            why = str(err)
        except Exception as err:  # noqa: BLE001 - USB stacks raise their own types
            why = f"USB session ended: {type(err).__name__}"
        self.state.update({"running": False, "message": why,
                           "sent_bytes": session.sent_bytes})

    def stop(self) -> dict:
        with self._lock:
            if self._session is not None:
                self._session.stopped.set()
        return self.status()


_SERVER = DbiServer()


def server() -> DbiServer:
    return _SERVER
