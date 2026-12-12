"""Exact local ROM hashing for the initial RetroAchievements platforms."""
import hashlib
import http.client
import json
import re
import threading
import time
from pathlib import Path

from urllib.parse import urlencode

KEY_ENV = "ROMARR_RETROACHIEVEMENTS_API_KEY"
SYSTEMS = {"snes": 3, "psx": 12}
FORMATS = {"snes": {".smc", ".sfc"}, "psx": {".iso", ".bin", ".cue"}}
_HOST = "retroachievements.org"
_PATH = "/API/API_GetGameList.php"
LIMIT = 64 << 20  # rcheevos MAX_BUFFER_SIZE

def _inside(path, root):
    """Resolve to a regular file confined to the owning library."""
    path = path.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Not a regular file in the library")
    return path

def _track(path, root):
    """Locate track 01; reject unsupported layouts and escaping CUE references."""
    layouts = {"MODE1/2048": (2048, 0), "MODE1/2352": (2352, 16),
               "MODE2/2352": (2352, 24), "MODE2/2336": (2336, 8)}
    if path.suffix.lower() == ".iso":
        return path, 0, ((2048, 0),)
    if path.suffix.lower() == ".bin":
        return path, 0, tuple(layouts.values())
    with path.open("rb") as stream:
        data = stream.read((256 << 10) + 1)
    if len(data) > (256 << 10):
        raise ValueError("CUE sheet too large")
    filename = mode = None
    for line in data.decode("utf-8-sig").splitlines():
        match = re.fullmatch(r'\s*FILE\s+(?:"([^"]+)"|(\S+))\s+BINARY\s*', line, re.I)
        if match:
            if mode:
                break
            filename = (match[1] or match[2]).replace("\\", "/")
        track = re.fullmatch(r"\s*TRACK\s+(\d+)\s+(\S+)\s*", line, re.I)
        if track:
            if mode or int(track[1]) != 1:
                break
            mode = track[2].upper()
        index = re.fullmatch(r"\s*INDEX\s+01\s+(\d+):(\d\d):(\d\d)\s*", line, re.I)
        if mode in layouts and index and filename:
            relative = Path(filename)
            minutes, seconds, frames = map(int, index.groups())
            if relative.is_absolute() or ":" in filename or ".." in relative.parts or seconds >= 60 or frames >= 75:
                raise ValueError("Invalid CUE track")
            trackfile = _inside(path.parent / relative, root)
            if trackfile.suffix.lower() == ".bin":
                return trackfile, (minutes * 60 + seconds) * 75 + frames, (layouts[mode],)
    raise ValueError("Unsupported first track")

class _Disc:
    """Read bounded directory records and sectors from a conventional ISO9660 disc."""

    def __init__(self, stream, track, layouts):
        self.stream = stream
        for self.stride, offset in layouts:
            self.base = track * self.stride + offset
            try:
                pvd = self.sector(16)
            except ValueError:
                continue
            if pvd.startswith(b"\x01CD001") and pvd[128:130] == b"\x00\x08":
                self.root = self.extent(pvd[156:190])
                return
        raise ValueError("Unsupported primary volume")

    def sector(self, index):
        """Return a complete 2048-byte data sector."""
        self.stream.seek(self.base + index * self.stride)
        data = self.stream.read(2048)
        if len(data) != 2048:
            raise ValueError("Truncated disc")
        return data

    @staticmethod
    def extent(row):
        """Read the little-endian location and length."""
        return int.from_bytes(row[2:6], "little"), int.from_bytes(row[10:14], "little")

    def find(self, path):
        """Follow ISO directory records and match case-insensitively without versions."""
        names = path.split(b"\\")
        if len(names) > 8 or any(x in {b"", b".", b".."} for x in names):
            return None
        start, size = self.root
        for i, name in enumerate(names):
            if not start or not 0 < size <= 4 << 20:
                return None
            found = None
            for sector in range((size + 2047) // 2048):
                block = self.sector(start + sector)
                offset = 0
                while offset < min(2048, size - 2048 * sector):
                    length = block[offset]
                    if not length:
                        break
                    row = block[offset:offset + length]
                    if len(row) != length or length < 34 or row[32] > length - 33:
                        raise ValueError("Invalid ISO directory record")
                    offset += length
                    ident = row[33:33 + row[32]].split(b";", 1)[0]
                    if ident.upper() == name.upper() and bool(row[25] & 2) == (i + 1 < len(names)):
                        if row[25] & 128:
                            raise ValueError("Multi-extent images are unsupported")
                        found = self.extent(row)
                        break
                if found:
                    break
            if not found:
                return None
            start, size = found
        return (start, size) if start else None

def rom_hash(path, platform, root):
    """Return the official local content hash, or None for unsupported media."""
    try:
        root = root.resolve(strict=True)
        path = _inside(path, root)
        if path.suffix.lower() not in FORMATS.get(platform, ()):
            return None
        digest = hashlib.md5(usedforsecurity=False)  # nosec B324: public content identifier
        if platform == "snes":
            with path.open("rb") as roma:
                size = roma.seek(0, 2)
                skip = 512 if size % 0x2000 == 512 else 0
                if size <= skip:
                    return None
                roma.seek(skip)
                left = min(size - skip, LIMIT)
                while left:
                    data = roma.read(min(left, 256 << 10))
                    if not data:
                        return None
                    digest.update(data)
                    left -= len(data)
            return digest.hexdigest()

        image, track, layouts = _track(path, root)
        with image.open("rb") as stream:
            disc = _Disc(stream, track, layouts)
            cnf = disc.find(b"SYSTEM.CNF")
            boot = (re.search(rb"^BOOT[ \t]*=[ \t]*(?:cdrom:)?\\*([^;\s]+)",
                              disc.sector(cnf[0])[:2047].split(b"\0", 1)[0], re.M) if cnf else None)
            name = boot[1][:63] if boot else b"PSX.EXE"
            file = disc.find(name)
            if file is None and name != b"PSX.EXE":
                name = b"PSX.EXE"
                file = disc.find(name)
            if file is None:
                return None
            sector, size = file
            first = disc.sector(sector)
            if first.startswith(b"PS-X EXE"):
                size = 2048 + int.from_bytes(first[28:32], "little")
            if not size:
                return None
            size = min(size, LIMIT)
            digest.update(name)
            for i in range((size + 2047) // 2048):
                digest.update(disc.sector(sector + i)[:min(2048, size - i * 2048)])
            return digest.hexdigest()
    except (OSError, ValueError, RuntimeError):
        return None

class Catalogue:
    """Cache console catalogues for a day; never send a ROM or its hash."""

    def __init__(self):
        self._data = {}
        self._retry = {}
        self._locks = {system: threading.Lock() for system in SYSTEMS.values()}
        self.hash_slots = threading.BoundedSemaphore(2)

    def check(self, platform, key, digest):
        """Return only the exact hash result, or an explicit transient status."""
        system = SYSTEMS[platform]
        now = time.monotonic()
        entry = self._data.get(system)
        if not entry or now >= entry[0]:
            lock = self._locks[system]
            if not lock.acquire(blocking=False):
                return {"status": "busy"}
            try:
                entry = self._data.get(system)
                if not entry or now >= entry[0]:
                    if now < self._retry.get(system, 0):
                        return {"status": "unavailable"}
                    try:
                        entry = (now + 86400, self._download(system, key))
                    except (OSError, ValueError, http.client.HTTPException):
                        self._retry[system] = time.monotonic() + 300
                        return {"status": "unavailable"}  # never log an exception containing the key
                    self._data[system] = entry
            finally:
                lock.release()
        hit = entry[1].get(digest)
        if hit is None:
            return {"status": "no_match"}
        return {"status": "available", "game_id": hit[0], "achievements": hit[1]}

    @staticmethod
    def _download(system, key):
        """Read only the fixed HTTPS catalogue, with redirect, timeout and size limits."""
        data = bytearray()
        deadline = time.monotonic() + 12
        # The official endpoint takes its key in the query string, so do not
        # send this through clients that log every URL when LOG_LEVEL=DEBUG.
        # HTTPSConnection never follows redirects; keep debuglevel at zero.
        connection = http.client.HTTPSConnection(_HOST, timeout=3)
        try:
            query = urlencode({"y": key, "i": system, "f": 1, "h": 1})
            connection.request("GET", _PATH + "?" + query,
                               headers={"User-Agent": "ROMarr (RetroAchievements availability)"})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError("Catalogue unavailable")
                while True:
                    if time.monotonic() > deadline:
                        raise ValueError("Catalogue exceeds time budget")
                    chunk = response.read1(32768)
                    if not chunk:
                        break
                    if len(data) + len(chunk) > (16 << 20):
                        raise ValueError("Catalogue exceeds size budget")
                    data.extend(chunk)
        finally:
            connection.close()
        rows = json.loads(data)
        if not isinstance(rows, list):
            raise ValueError("Invalid catalogue")
        result = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("ConsoleID") != system:
                continue
            game, count, hashes = row.get("ID"), row.get("NumAchievements"), row.get("Hashes")
            if type(game) is not int or game <= 0 or type(count) is not int or count <= 0:
                continue
            if isinstance(hashes, list):
                for value in hashes:
                    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{32}", value, re.ASCII):
                        result.setdefault(value.lower(), (game, count))
        if not result:
            raise ValueError("No valid catalogue hashes")
        return result
