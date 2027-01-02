"""Exact local ROM hashing for the initial RetroAchievements platforms."""
import hashlib
import http.client
import io
import json
import os
import re
import socket
import threading
import time
import zlib
from pathlib import Path

from urllib.parse import urlencode, urljoin, urlsplit
import zipfile

from . import chd_reader, rvz_reader

KEY_ENV = "ROMARR_RETROACHIEVEMENTS_API_KEY"
SYSTEMS = {"snes": 3, "psx": 12, "gba": 5, "nes": 7, "gb": 4, "gbc": 6, "sms": 11, "gamegear": 15,
           "genesis-slash-megadrive": 1, "dc": 40, "segacd": 9,
           "turbografx-16-slash-pc-engine-cd": 76, "ps2": 21, "psp": 41, "ngc": 16}
FORMATS = {"snes": {".smc", ".sfc"}, "psx": {".iso", ".bin", ".cue", ".chd"}, "gba": {".gba"}, "nes": {".nes"},
           "gb": {".gb", ".gbc"}, "gbc": {".gbc", ".gb"}, "sms": {".sms"}, "gamegear": {".gg"},
           # Not .smd: interleaved dumps hash differently from RetroAchievements' plain ROMs.
           "genesis-slash-megadrive": {".md", ".gen", ".bin"},
           # A GD-ROM is hashed from a CHD only, for now: its high-density area
           # is a separate track a cue sheet or GDI places at sector 45000.
           "dc": {".chd"},
           "segacd": {".chd", ".cue", ".iso", ".bin"},
           # From a CHD only, for now: the disc boots from its first data
           # track, usually track 2, which ROMarr does not find in a cue sheet,
           # so a cue/bin download cannot be checked and a repair refuses it.
           "turbografx-16-slash-pc-engine-cd": {".chd"},
           # A CD or DVD CHD, an ISO, or a CD's cue sheet with its bin.
           "ps2": {".chd", ".iso", ".cue", ".bin"},
           # A UMD as a DVD CHD or an ISO; not a CSO, which ROMarr does not read.
           "psp": {".chd", ".iso"},
           # Dolphin's RVZ, or a full ISO (an NKit ISO is shrunk and hashes differently).
           "ngc": {".rvz", ".iso", ".gcm"}}
_HOST = "retroachievements.org"
_PATH = "/API/API_GetGameList.php"
LIMIT = 64 << 20  # rcheevos MAX_BUFFER_SIZE
HASH = re.compile(r"[0-9a-f]{32}")
# Platforms content_hash can identify from bytes in memory.
CARTRIDGES = {"snes", "gba", "nes", "gb", "gbc", "sms", "gamegear", "genesis-slash-megadrive"}
#: Disc platforms. Their hash is read from an image on disk (a CHD, an ISO, or
#: a CUE with its tracks), never from bytes in memory, so patching stays
#: cartridge-only. A Dreamcast disc is read from a CHD only: a downloaded
#: cue/bin or GDI set cannot be checked yet, so it is refused, never filed.
DISCS = {"psx", "dc", "segacd", "turbografx-16-slash-pc-engine-cd", "ps2", "psp", "ngc"}
#: Library backends name some platforms their own way: RomM files Genesis
#: games under `genesis` and TurboGrafx-CD games under `turbografx-cd`, and
#: ROMarr reads a library row's platform as given.
ALIASES = {"genesis": "genesis-slash-megadrive", "turbografx-cd": "turbografx-16-slash-pc-engine-cd"}
for _alias, _slug in ALIASES.items():
    SYSTEMS[_alias], FORMATS[_alias] = SYSTEMS[_slug], FORMATS[_slug]
    (CARTRIDGES if _slug in CARTRIDGES else DISCS).add(_alias)
#: Every platform ROMarr's RetroAchievements check covers.
CHECKED = CARTRIDGES | DISCS
#: The images of a disc set folder, in the order one is chosen to hash.
_SET_IMAGES = (".cue", ".chd", ".iso")
_INES = b"NES\x1a"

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

    def __init__(self, stream, track, layouts, volume=16):
        self.stream = stream
        for self.stride, offset in layouts:
            self.base = track * self.stride + offset
            try:
                pvd = self.sector(volume)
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

def _chd_disc(stream):
    """The first track of a CD CHD, or a DVD CHD, as an ISO9660 disc."""
    chd = chd_reader.open_chd(stream)
    if isinstance(chd, chd_reader.ChdDvd):
        return _Disc(chd_reader.DvdStream(chd), 0, ((chd_reader.DVD_SECTOR, 0),))
    track = chd.tracks[0]
    offset = chd_reader.DATA_OFFSET.get(track["type"].upper())
    if offset is None:
        raise ValueError("Unsupported first track")
    return _Disc(chd_reader.TrackStream(chd, track), 0, ((chd_reader.SECTOR, offset),))

#: A GD-ROM's IP.BIN begins with this hardware ID (https://mc.pp.se/dc/ip0000.bin.html).
_KATANA = b"SEGA SEGAKATANA "


def _dreamcast_hash(chd):
    """RetroAchievements' Dreamcast hash: IP.BIN's first 256 bytes, then the boot file's bytes.

    As rcheevos `rc_hash_dreamcast`: IP.BIN is the first sector of track 3,
    where a GD-ROM's high-density area starts, and names the boot file (at
    byte 96, up to 16 characters before a space). The file is found through
    track 3's ISO9660 volume, whose sector numbers count from the start of the
    disc, and is read from whichever track holds it, usually the last. As in
    `rc_hash_cd_file`, the file's own length is hashed, up to 64 MiB.
    """
    if (not chd.gdrom or len(chd.tracks) < 3
            or chd_reader.DATA_OFFSET.get(chd.tracks[2]["type"].upper()) is None):
        return None  # a GD-ROM, as chdman writes one from a GDI, with its CHGD track metadata
    first = chd.tracks[2]["lba"]
    disc = _Disc(chd_reader.SectorStream(chd), 0, ((2048, 0),), volume=first + 16)
    meta = disc.sector(first)[:256]
    if not meta.startswith(_KATANA):
        return None
    boot = re.match(rb"[^ \t\n\v\f\r]{1,16}", meta[96:112])
    if boot is None:
        return None
    file = disc.find(boot[0])
    if file is None:
        return None
    sector, size = file
    size = min(size, LIMIT)
    if not size:
        return None
    digest = hashlib.md5(meta, usedforsecurity=False)  # nosec B324: public content identifier
    for i in range((size + 2047) // 2048):
        digest.update(disc.sector(sector + i)[:min(2048, size - i * 2048)])
    return digest.hexdigest()

#: What a Sega CD's first sector opens with. rcheevos (`rc_hash_sega_cd`)
#: accepts a Saturn's system ID as well, so ROMarr does too: a Saturn disc
#: filed as a Sega CD gets the hash RetroAchievements gives it, which matches
#: no Sega CD release.
_SEGA_CD = (b"SEGADISCSYSTEM  ", b"SEGA SEGASATURN ")


def _sega_cd_hash(head):
    """RetroAchievements' Sega CD hash: the first 512 bytes of the disc, its volume and ROM headers."""
    head = bytes(head[:512])
    if len(head) < 512 or not head.startswith(_SEGA_CD):
        return None
    return hashlib.md5(head, usedforsecurity=False).hexdigest()  # nosec B324: public content identifier


def _sega_cd_head(path, root):
    """The first 512 bytes of a Sega CD's first track, from a CHD, a cue sheet, an ISO, or a bin."""
    if path.suffix.lower() == ".chd":
        with path.open("rb") as stream:
            chd = chd_reader.ChdCd(stream)
            track = chd.tracks[0]
            offset = chd_reader.DATA_OFFSET.get(track["type"].upper())
            if offset is None:
                return b""
            return chd_reader.TrackStream(chd, track).read(chd_reader.SECTOR)[offset:offset + 512]
    image, track, layouts = _track(path, root)
    with image.open("rb") as stream:
        # A bare bin could be any layout; the system ID says which one it is.
        for stride, offset in layouts:
            stream.seek(track * stride + offset)
            head = stream.read(512)
            if head.startswith(_SEGA_CD):
                return head
    return b""


#: Sector 1 of a PC Engine CD's first data track holds this at byte 32
#: (http://shu.sheldows.com/shu/download/pcedocs/pce_cdrom.html).
_PCE_CD = b"PC Engine CD-ROM SYSTEM"


def _pce_cd_hash(chd):
    """RetroAchievements' PC Engine CD (TurboGrafx-CD) hash, as rcheevos `rc_hash_pce_cd`.

    The first data track's sector 1 is the boot header: its first three
    bytes give the boot program's sector in the track, the fourth how many
    sectors it fills, and its last 22 bytes the disc's title. The hash is the
    title, then those sectors, counted from the track's first sector after
    any pregap the CHD stores.

    Two kinds of disc have no hash, as RAHasher 1.8.4 gives them none: a CHD
    whose data track has a pregap the image does not store (chdman's PGTYPE
    without `V`; RAHasher hashes the same disc as a cue sheet, but not as
    such a CHD), and a GameExpress disc, which has no boot header and boots
    `BOOT.BIN` from an ISO9660 volume, as newer rcheevos hashes it.
    """
    track = next((row for row in chd.tracks if row["type"].upper() != "AUDIO"), None)
    if track is None:
        return None
    offset = chd_reader.DATA_OFFSET.get(track["type"].upper())
    if offset is None or (track["pregap"] and not track["pgtype"].upper().startswith("V")):
        return None
    stream = chd_reader.TrackStream(chd, track)

    def sector(number):
        stream.seek(number * chd_reader.SECTOR + offset)
        data = stream.read(2048)
        if len(data) != 2048:
            raise ValueError("Truncated disc")
        return data

    head = sector(1)[:128]
    if head[32:32 + len(_PCE_CD)] != _PCE_CD:
        return None
    digest = hashlib.md5(head[106:128], usedforsecurity=False)  # nosec B324: public content identifier
    first, count = int.from_bytes(head[:3], "big"), head[3]
    for number in range(first, first + count):
        digest.update(sector(number))
    return digest.hexdigest()


# rcheevos skips every backslash after the device, not only one.
_PS2_BOOT = re.compile(rb"^BOOT2\s*=?\s*(?:cdrom0:)?\\*([^\s;]*)", re.M)


def _ps2_hash(disc):
    """RetroAchievements' PlayStation 2 hash: the boot executable's name, then its bytes.

    As rcheevos `rc_hash_ps2`: SYSTEM.CNF's `BOOT2` line names the
    executable (after `cdrom0:\\`, up to a `;` or a space, at most 63
    characters). rcheevos only warns when the file is not an ELF; RAHasher
    1.8.4 hashes it all the same, and so does ROMarr. Without the line or the
    file, no hash.
    """
    cnf = disc.find(b"SYSTEM.CNF")
    if cnf is None:
        return None
    boot = _PS2_BOOT.search(disc.sector(cnf[0])[:2047].split(b"\0", 1)[0])
    name = boot[1][:63] if boot else b""
    file = disc.find(name) if name else None
    if file is None:
        return None
    sector, size = file
    size = min(size, LIMIT)
    if not size:
        return None
    digest = hashlib.md5(name, usedforsecurity=False)  # nosec B324: public content identifier
    for i in range((size + 2047) // 2048):
        digest.update(disc.sector(sector + i)[:min(2048, size - i * 2048)])
    return digest.hexdigest()


def _psp_hash(disc):
    """RetroAchievements' PSP hash: PSP_GAME/PARAM.SFO, then PSP_GAME/SYSDIR/EBOOT.BIN.

    As rcheevos `rc_hash_psp`: both files' bytes, each up to 64 MiB, in that
    order. A disc without either has no hash.
    """
    files = [disc.find(b"PSP_GAME\\PARAM.SFO"), disc.find(b"PSP_GAME\\SYSDIR\\EBOOT.BIN")]
    if None in files:
        return None
    digest = hashlib.md5(usedforsecurity=False)  # nosec B324: public content identifier
    for sector, size in files:
        size = min(size, LIMIT)
        for i in range((size + 2047) // 2048):
            digest.update(disc.sector(sector + i)[:min(2048, size - i * 2048)])
    return digest.hexdigest()


#: A GameCube disc header holds this magic word at 0x1C (Wii discs hold theirs at 0x18).
_GAMECUBE = b"\xc2\x33\x9f\x3d"


def _gamecube_hash(disc, size):
    """RetroAchievements' GameCube hash: the disc and apploader headers, then main.dol's segments.

    As rcheevos `rc_hash_gamecube`: the first 0x2440 bytes, the apploader's
    0x20-byte header, body and trailer (at most 1 MiB in all), then each of
    main.dol's 7 code and 11 data segments at the disc offsets its header
    gives. `disc` is a seekable stream of the disc's bytes, `size` its length.
    rcheevos reads past the end without noticing; a disc whose header points
    there has no hash here.
    """
    def read(offset, length):
        if offset + length > size:
            raise ValueError("GameCube disc is shorter than its header says")
        disc.seek(offset)
        data = disc.read(length)
        if len(data) != length:
            raise ValueError("GameCube disc is shorter than its header says")
        return data

    if read(0x1C, 4) != _GAMECUBE:
        return None
    body, trailer = int.from_bytes(read(0x2454, 4), "big"), int.from_bytes(read(0x2458, 4), "big")
    header = read(0, min(0x2440 + 0x20 + body + trailer, 1 << 20))
    digest = hashlib.md5(header, usedforsecurity=False)  # nosec B324: public content identifier
    dol = read(int.from_bytes(header[0x420:0x424], "big"), 0xD8)
    for ix in range(18):
        offset = int.from_bytes(dol[ix * 4:ix * 4 + 4], "big")
        length = int.from_bytes(dol[0x90 + ix * 4:0x94 + ix * 4], "big")
        while length:
            step = min(length, 1 << 20)
            digest.update(read(offset, step))
            offset, length = offset + step, length - step
    return digest.hexdigest()


def _boot_hash(disc):
    """RetroAchievements' PlayStation hash: the boot executable's name, then its bytes."""
    digest = hashlib.md5(usedforsecurity=False)  # nosec B324: public content identifier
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

def _copier_header(size):
    """SNES copier headers are 512 bytes beyond a multiple of 8 KiB."""
    return 512 if size % 0x2000 == 512 else 0

def _header(platform, size, head=b""):
    """Bytes before the ROM that RetroAchievements skips, as rcheevos does.

    An SNES copier header, found by the file's size, and an NES iNES header,
    16 bytes found by its signature. Every other cartridge is hashed whole.
    `head` is the file's first bytes.
    """
    if platform == "snes":
        return _copier_header(size)
    if platform == "nes" and head[:4] == _INES:
        return 16
    return 0

def _zip_hash(path, platform):
    """Hash the single cartridge ROM in a zip, streamed in bounded chunks and never extracted."""
    try:
        with zipfile.ZipFile(path) as archive:
            roms = [info for info in archive.infolist()
                    if not info.is_dir() and Path(info.filename).suffix.lower() in FORMATS[platform]]
            if len(roms) != 1:
                return None
            info = roms[0]
            if info.flag_bits & 0x1 or info.file_size > LIMIT + 512:
                return None
            digest = hashlib.md5(usedforsecurity=False)  # nosec B324: public content identifier
            with archive.open(info) as member:
                head = member.read(min(16, info.file_size))
                skip = _header(platform, info.file_size, head)
                if info.file_size <= skip:
                    return None
                left = min(info.file_size - skip, LIMIT)
                if skip > len(head):
                    if len(member.read(skip - len(head))) != skip - len(head):
                        return None
                elif skip < len(head):
                    digest.update(head[skip:skip + left])
                    left -= len(head[skip:skip + left])
                while left:
                    data = member.read(min(left, 256 << 10))
                    if not data:
                        return None
                    digest.update(data)
                    left -= len(data)
            return digest.hexdigest()
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error, EOFError):
        return None

def rom_bytes(path, platform, limit):
    """The cartridge ROM a library file holds, as (name, bytes), or None.

    The file itself, or the only ROM in a zip, by the rules `rom_hash` uses.
    Nothing over `limit` bytes is read.
    """
    if platform not in CARTRIDGES:
        return None
    try:
        path = Path(path)
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                roms = [info for info in archive.infolist()
                        if not info.is_dir() and Path(info.filename).suffix.lower() in FORMATS.get(platform, ())]
                if len(roms) != 1 or roms[0].flag_bits & 0x1 or not 0 < roms[0].file_size <= limit:
                    return None
                with archive.open(roms[0]) as member:
                    data = member.read(limit + 1)
                if len(data) != roms[0].file_size:
                    return None
                return Path(roms[0].filename).name, data
        if path.suffix.lower() not in FORMATS.get(platform, ()) or not 0 < path.stat().st_size <= limit:
            return None
        return path.name, path.read_bytes()
    except (OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error, EOFError):
        return None

def hashes_loose(platform, name):
    """Whether ROMarr can compute the official hash of this loose cartridge file or disc image."""
    return platform in CHECKED and Path(name).suffix.lower() in FORMATS[platform]

def hashes_file(platform, name):
    """Whether ROMarr can compute the official hash of this library file, zipped or loose."""
    return hashes_loose(platform, name) or (platform in CARTRIDGES and Path(name).suffix.lower() == ".zip")

def content_hash(data, platform, name):
    """Return the official hash of cartridge bytes in memory, or None when unsupported."""
    if platform not in CARTRIDGES or not hashes_loose(platform, name):
        return None
    skip = _header(platform, len(data), bytes(data[:16]))
    if len(data) <= skip:
        return None
    return hashlib.md5(memoryview(data)[skip:skip + LIMIT],  # nosec B324: public content identifier
                       usedforsecurity=False).hexdigest()

def cache_stamp(path):
    """A file's (size, modification time) for a hash cache; a cue sheet's covers its tracks too.

    A cue is hashed through the bins it names, so a bin that changes must
    change the cue's stamp. Its second field is then a fingerprint of the
    sheet's and each track's name, size and modification time, so a bin
    replaced by one of the same size and an older time still changes it.
    Raises OSError when the file itself is missing.
    """
    path = Path(path)
    found = path.stat()
    size, mtime = found.st_size, found.st_mtime_ns
    if path.suffix.lower() != ".cue" or size > 256 << 10:
        return size, mtime
    parts = [("", size, mtime)]
    for line in path.read_bytes().decode("utf-8-sig", "replace").splitlines():
        match = re.fullmatch(r'\s*FILE\s+(?:"([^"]+)"|(\S+))\s+BINARY\s*', line, re.I)
        if not match:
            continue
        relative = Path((match[1] or match[2]).replace("\\", "/"))
        if relative.is_absolute() or ".." in relative.parts:
            continue
        try:
            track = (path.parent / relative).stat()
        except (OSError, ValueError):  # ValueError: a name with a NUL in it
            continue
        size += track.st_size
        parts.append((relative.as_posix(), track.st_size, track.st_mtime_ns))
    if len(parts) == 1:
        return size, mtime
    fingerprint = hashlib.blake2b(repr(parts).encode(), digest_size=8).digest()
    return size, int.from_bytes(fingerprint, "big") >> 1


def set_image(folder, platform):
    """The one disc image a staged set folder holds, to hash; or None.

    A cue/bin set is hashed through its sheet, which names its tracks. A
    folder with several discs, or with no image ROMarr reads, has no single
    image, so None.
    """
    if platform not in DISCS:
        return None
    try:
        files = [path for path in Path(folder).rglob("*") if path.is_file()]
    except OSError:
        return None
    # A cue's bins are its tracks, not images; any second image is another disc.
    images = [path for path in files if path.suffix.lower() in _SET_IMAGES]
    return images[0] if len(images) == 1 else None

def rom_hash(path, platform, root):
    """Return the official local content hash, or None for unsupported media."""
    try:
        root = root.resolve(strict=True)
        path = _inside(path, root)
        if platform in CARTRIDGES and path.suffix.lower() == ".zip":
            return _zip_hash(path, platform)
        if path.suffix.lower() not in FORMATS.get(platform, ()):
            return None
        digest = hashlib.md5(usedforsecurity=False)  # nosec B324: public content identifier
        if platform in CARTRIDGES:
            with path.open("rb") as roma:
                size = roma.seek(0, 2)
                roma.seek(0)
                skip = _header(platform, size, roma.read(16))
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

        if platform == "dc":
            with path.open("rb") as stream:
                return _dreamcast_hash(chd_reader.ChdCd(stream))
        if platform == "segacd":
            return _sega_cd_hash(_sega_cd_head(path, root))
        if ALIASES.get(platform, platform) == "turbografx-16-slash-pc-engine-cd":
            with path.open("rb") as stream:
                return _pce_cd_hash(chd_reader.ChdCd(stream))
        if platform == "ngc":
            with path.open("rb") as stream:
                if path.suffix.lower() == ".rvz":
                    disc = rvz_reader.RvzDisc(stream)
                    return _gamecube_hash(rvz_reader.RvzStream(disc), disc.size)
                return _gamecube_hash(stream, stream.seek(0, 2))
        hasher = {"ps2": _ps2_hash, "psp": _psp_hash}.get(platform, _boot_hash)
        if path.suffix.lower() == ".chd":
            with path.open("rb") as stream:
                return hasher(_chd_disc(stream))
        image, track, layouts = _track(path, root)
        with image.open("rb") as stream:
            return hasher(_Disc(stream, track, layouts))
    except (OSError, ValueError, RuntimeError):
        return None

_DAY = 86400


def _read_cache(path):
    """A saved cache file's JSON, or None when it is missing, unreadable or another version."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) and data.get("version") == 1 else None


def _write_cache(path, data):
    """Write a cache file atomically, private to ROMarr; a failure only costs a fetch later."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = path.with_name(path.name + ".partial")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, **data}, handle)
        os.replace(temp, path)
    except OSError:
        pass


class Catalogue:
    """Cache console catalogues for a day; never send a ROM or its hash.

    With a `cache_dir`, the catalogues and release lists are also kept on disk
    with their expiry, so a restart does not fetch them all again. They are
    public RetroAchievements data; the key is never written.
    """

    def __init__(self, cache_dir=None):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self._releases_loaded = False
        self._data = {}
        self._retry = {}
        self._locks = {system: threading.Lock() for system in SYSTEMS.values()}
        self.hash_slots = threading.BoundedSemaphore(2)
        self._releases = {}
        self._release_retry = {}
        self._release_lock = threading.Lock()

    def _entry(self, platform, key):
        """Return the cached (expiry, hashes, titles) entry, or a transient status."""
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
                    entry = self._saved_console(system, now)
                    if entry is None:
                        if now < self._retry.get(system, 0):
                            return {"status": "unavailable"}
                        try:
                            entry = (now + _DAY, *self._download(system, key))
                        except (OSError, ValueError, http.client.HTTPException):
                            self._retry[system] = time.monotonic() + 300
                            return {"status": "unavailable"}  # never log an exception containing the key
                        self._save_console(system, entry)
                    self._data[system] = entry
            finally:
                lock.release()
        return entry

    def _saved_console(self, system, now):
        """A console catalogue saved before a restart, while it has not expired; or None."""
        if self.cache_dir is None:
            return None
        data = _read_cache(self.cache_dir / f"console-{system}.json")
        try:
            left = float(data["expires"]) - time.time()
            hashes = {str(h): (int(g), int(c)) for h, (g, c) in data["hashes"].items() if HASH.fullmatch(str(h))}
            titles = {int(g): str(t)[:200] for g, t in data["titles"].items()}
        except (TypeError, KeyError, ValueError, AttributeError):
            return None
        if not 0 < left <= _DAY or not hashes:
            return None
        return (now + left, hashes, titles)

    def _save_console(self, system, entry):
        if self.cache_dir is not None:
            _write_cache(self.cache_dir / f"console-{system}.json", {
                "expires": time.time() + max(0.0, entry[0] - time.monotonic()),
                "hashes": {h: list(v) for h, v in entry[1].items()},
                "titles": {str(g): t for g, t in entry[2].items()}})

    def _load_releases(self, now):
        """Release lists saved before a restart, merged in once; expired ones are dropped."""
        self._releases_loaded = True
        if self.cache_dir is None:
            return
        data = _read_cache(self.cache_dir / "releases.json")
        try:
            rows = data["rows"].items()
        except (TypeError, KeyError, AttributeError):
            return
        wall = time.time()
        for game_id, entry in rows:
            try:
                expires, listed = entry
                left = float(expires) - wall
                if 0 < left <= _DAY and isinstance(listed, list) and all(map(_cached_release, listed)):
                    self._releases.setdefault(int(game_id), (now + left, [dict(r) for r in listed]))
            except (TypeError, ValueError):
                continue
            if len(self._releases) >= _RELEASE_CACHE:
                break

    def _save_releases(self):
        if self.cache_dir is not None:
            mono, wall = time.monotonic(), time.time()
            _write_cache(self.cache_dir / "releases.json", {"rows": {
                str(game_id): [wall + max(0.0, expires - mono), rows]
                for game_id, (expires, rows) in list(self._releases.items())}})

    def check(self, platform, key, digest):
        """Return only the exact hash result, or an explicit transient status."""
        entry = self._entry(platform, key)
        if isinstance(entry, dict):
            return entry
        hit = entry[1].get(digest)
        if hit is None:
            return {"status": "no_match"}
        return {"status": "available", "game_id": hit[0], "achievements": hit[1]}

    def title(self, platform, key, game_id):
        """A set's title from the cached console catalogue, or ""."""
        entry = self._entry(platform, key)
        return "" if isinstance(entry, dict) else str(entry[2].get(game_id) or "")

    def games_named(self, platform, key, name):
        """Suggest sets whose title matches a file name; a suggestion, never evidence."""
        entry = self._entry(platform, key)
        if isinstance(entry, dict):
            return entry
        wanted = _title_key(name)
        games = [{"game_id": game, "title": title} for game, title in entry[2].items()
                 if wanted and _title_key(title) == wanted]
        # A plain file most likely belongs to the main set. Offer subsets and
        # ~Hack~ sets, whose titles fold to the same words, only without one.
        plain = [game for game in games if not _tagged_set(game["title"])]
        games = (plain or games)[:10]
        return {"status": "available", "games": games} if games else {"status": "no_match"}

    def has_releases(self, game_id):
        """Whether a set's release list is cached and fresh, so reading it costs no request."""
        now = time.monotonic()
        if not self._releases_loaded:
            with self._release_lock:
                if not self._releases_loaded:
                    self._load_releases(now)
        cached = self._releases.get(game_id)
        return bool(cached) and now < cached[0]

    def releases(self, platform, key, game_id):
        """List a set's supported releases, English first, cached for a day per set."""
        entry = self._entry(platform, key)
        if isinstance(entry, dict):
            return entry
        title = entry[2].get(game_id)
        if title is None:
            return {"status": "no_match"}
        now = time.monotonic()
        if not self._releases_loaded:
            with self._release_lock:
                if not self._releases_loaded:
                    self._load_releases(now)
        cached = self._releases.get(game_id)
        if not cached or now >= cached[0]:
            if not self._release_lock.acquire(blocking=False):
                return {"status": "busy"}
            try:
                cached = self._releases.get(game_id)
                if not cached or now >= cached[0]:
                    if now < self._release_retry.get(game_id, 0):
                        return {"status": "unavailable"}
                    try:
                        rows = _releases(_fetch(_HASHES_PATH, {"y": key, "i": game_id}, 1 << 20))
                    except (OSError, ValueError, http.client.HTTPException):
                        if len(self._release_retry) >= _RELEASE_CACHE:
                            self._release_retry.clear()
                        self._release_retry[game_id] = time.monotonic() + 300
                        return {"status": "unavailable"}  # never log an exception containing the key
                    while len(self._releases) >= _RELEASE_CACHE:
                        self._releases.pop(next(iter(self._releases)))
                    cached = self._releases[game_id] = (now + _DAY, rows)
                    self._save_releases()
            finally:
                self._release_lock.release()
        return {"status": "available", "game_id": game_id, "title": title,
                "releases": [dict(row) for row in cached[1]]}

    def patch_for(self, platform, key, digest):
        """Find the patch link RetroAchievements lists for one supported hash."""
        entry = self._entry(platform, key)
        if isinstance(entry, dict):
            return entry
        hit = entry[1].get(digest)
        if hit is None:
            return {"status": "no_match"}
        listed = self.releases(platform, key, hit[0])
        if listed.get("status") != "available":
            return listed
        release = next((row for row in listed["releases"] if row["hash"] == digest), None)
        if release is None:
            return {"status": "no_match"}
        if not patch_source(release["patch_url"]):
            return {"status": "no_patch", "game_id": hit[0], "name": release["name"]}
        return {"status": "available", "game_id": hit[0], "name": release["name"],
                "url": release["patch_url"]}

    @staticmethod
    def _download(system, key):
        """Read the console catalogue: supported hashes and the titles of sets with achievements."""
        rows = _fetch(_PATH, {"y": key, "i": system, "f": 1, "h": 1}, 16 << 20)
        if not isinstance(rows, list):
            raise ValueError("Invalid catalogue")
        result, titles = {}, {}
        for row in rows:
            if not isinstance(row, dict) or row.get("ConsoleID") != system:
                continue
            game, count, hashes = row.get("ID"), row.get("NumAchievements"), row.get("Hashes")
            if type(game) is not int or game <= 0 or type(count) is not int or count <= 0:
                continue
            if isinstance(row.get("Title"), str) and row["Title"].strip():
                titles[game] = row["Title"].strip()[:200]
            if isinstance(hashes, list):
                for value in hashes:
                    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{32}", value, re.ASCII):
                        result.setdefault(value.lower(), (game, count))
        if not result:
            raise ValueError("No valid catalogue hashes")
        return result, titles


_HASHES_PATH = "/API/API_GetGameHashes.php"
_RELEASE_CACHE = 2048
_GAME_LINK = re.compile(r"https?://(?:www\.)?retroachievements\.org/game/([1-9][0-9]{0,6})(?:[/?#]\S*)?"
                        r"|([1-9][0-9]{0,6})", re.ASCII | re.IGNORECASE)
_ENGLISH_REGIONS = {"usa", "europe", "world", "uk", "australia", "canada"}


def _fetch(path, query, limit):
    """GET one fixed RetroAchievements API path with redirect, timeout and size limits."""
    data = bytearray()
    deadline = time.monotonic() + 12
    # The official endpoint takes its key in the query string, so do not
    # send this through clients that log every URL when LOG_LEVEL=DEBUG.
    # HTTPSConnection never follows redirects; keep debuglevel at zero.
    connection = http.client.HTTPSConnection(_HOST, timeout=3)
    try:
        connection.request("GET", path + "?" + urlencode(query),
                           headers={"User-Agent": "ROMarr (RetroAchievements availability)"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("RetroAchievements API unavailable")
            while True:
                if time.monotonic() > deadline:
                    raise ValueError("Response exceeds time budget")
                chunk = response.read1(32768)
                if not chunk:
                    break
                if len(data) + len(chunk) > limit:
                    raise ValueError("Response exceeds size budget")
                data.extend(chunk)
    finally:
        connection.close()
    return json.loads(data)


def game_reference(value):
    """Return the set ID in a RetroAchievements game link or a bare ID, else None."""
    found = _GAME_LINK.fullmatch(str(value or "").strip())
    return int(found.group(1) or found.group(2)) if found else None


def english(name):
    """'explicit' for an En language tag, 'region' for an English-speaking region only."""
    groups = [group.strip() for group in re.findall(r"\(([^()]*)\)", name)]
    languages = [group for group in groups if re.fullmatch(r"[A-Z][a-z](?:[,+][A-Z][a-z])*", group)]
    if languages:
        return "explicit" if any("En" in re.split(r"[,+]", group) for group in languages) else ""
    regions = {region.strip().lower() for group in groups for region in group.split(",")}
    return "region" if regions & _ENGLISH_REGIONS else ""


def _tagged_release(name):
    """An MSU-1, hack or subset release rather than an ordinary one."""
    return name[:1] in "[~" or "[Subset" in name


_REGION_WORDS = frozenset({
    "usa", "europe", "japan", "world", "australia", "brazil", "canada", "china", "france",
    "germany", "hong kong", "italy", "korea", "netherlands", "spain", "sweden", "taiwan",
    "united kingdom", "uk", "asia", "scandinavia", "russia", "unknown"})


def _regions(name):
    """The No-Intro region group of a release or file name, as lowercase words."""
    for group in re.findall(r"\(([^()]*)\)", str(name or "")):
        words = {word.strip().lower() for word in group.split(",")}
        if words and words <= _REGION_WORDS:
            return words
    return set()


def rank_releases(releases, *, other_languages=True, prefer="retail", tagged=True, owned=""):
    """Apply the operator's criteria to a set's supported releases.

    English releases (an explicit En tag or an English-speaking region) come
    first, retail before patched or the reverse as preferred, then other
    languages when allowed. Tagged releases go last in their group or are left
    out. Among otherwise equal releases, those sharing the region of the
    `owned` file come first. Returns the kept releases and how many the
    criteria hid.
    """
    kept = [row for row in releases
            if (other_languages or row["english"]) and (tagged or not _tagged_release(row["name"]))]
    home = _regions(owned)

    def order(row):
        patched = bool(row["patch_url"])
        return (not row["english"], _tagged_release(row["name"]),
                patched if prefer == "retail" else not patched,
                row["english"] != "explicit", not (home & _regions(row["name"])), row["name"].lower())

    return sorted(kept, key=order), len(releases) - len(kept)


_DISC_OF_SET = re.compile(r"\(Disc [0-9A-Z]+\)", re.IGNORECASE)


def single_discs(platform, releases):
    """The releases a single disc can be replaced with: on a disc platform, not one disc of several.

    A "(Disc 1)" release is half a game: replacing one disc with it would
    leave the game incomplete. A multi-disc game is repaired with a whole set
    instead (see `disc_set_repair`).
    """
    if platform not in DISCS:
        return list(releases)
    return [row for row in releases if not _DISC_OF_SET.search(row["name"])]


def _tagged_set(title):
    """A subset or a tagged set such as ~Hack~ rather than the main achievement set."""
    return title.startswith("~") or "[Subset" in title


#: Suffixes a file name may end with, which are not part of its title.
_FILE_SUFFIXES = {suffix for formats in FORMATS.values() for suffix in formats} | {
    ".zip", ".7z", ".rar", ".m3u"}


def _title_key(name):
    """Fold a No-Intro file name or a set title to comparable words."""
    stem = str(name or "")
    # Only a real file suffix: a title such as "Colin McRae Rally 2.0" keeps its ".0".
    if Path(stem).suffix.lower() in _FILE_SUFFIXES:
        stem = stem[:-len(Path(stem).suffix)]
    stem = re.sub(r"\([^()]*\)|\[[^\[\]]*\]|~[^~]*~", " ", stem).strip()
    stem = re.sub(r"^(.*), (The|A|An)\b", r"\2 \1", stem)
    return " ".join(re.findall(r"[a-z0-9]+", stem.lower()))


def _releases(payload):
    """Keep well-formed supported releases, explicit English, then English regions, then others."""
    rows = payload.get("Results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invalid hash list")
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        digest, name = row.get("MD5"), row.get("Name")
        if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{32}", digest, re.ASCII)
                and isinstance(name, str) and name.strip()) or digest.lower() in seen:
            continue
        seen.add(digest.lower())
        labels = row.get("Labels") if isinstance(row.get("Labels"), list) else []
        patch = row.get("PatchUrl")
        name = name.strip()[:255]
        result.append({
            "name": name,
            "hash": digest.lower(),
            "labels": [label for label in labels[:10]
                       if isinstance(label, str) and re.fullmatch(r"[a-z0-9_-]{1,32}", label)],
            "patch_url": patch if isinstance(patch, str) and len(patch) <= 500
            and re.fullmatch(r"https://[^\s<>\"']+", patch) else "",
            "english": english(name),
        })
    order = {"explicit": 0, "region": 1, "": 2}
    # Within a tier, ordinary releases before tagged ones such as [MSU-1] or ~Hack~.
    return tuple(sorted(result, key=lambda row: (order[row["english"]], row["name"][:1] in "[~",
                                                 row["name"].lower())))


# RetroAchievements publishes its patches in one GitHub repository. A link
# there redirects once, from github.com to raw.githubusercontent.com.
_PATCH_ORIGINS = {"github.com": "/RetroAchievements/RAPatches/raw/",
                  "raw.githubusercontent.com": "/RetroAchievements/RAPatches/"}
PATCH_DOWNLOAD_LIMIT = 32 << 20
_PATCH_MEMBERS = 32


def patch_source(url):
    """Whether a link points into RetroAchievements' patch repository."""
    if not isinstance(url, str) or len(url) > 500:
        return False
    parts = urlsplit(url)
    prefix = _PATCH_ORIGINS.get(parts.hostname or "")
    return (parts.scheme == "https" and prefix is not None and parts.port is None
            and not parts.username and not parts.password and parts.netloc == parts.hostname
            and parts.path.startswith(prefix) and ".." not in parts.path
            and not re.search(r"%(2e|2f|5c)", parts.path, re.IGNORECASE))


def _cached_release(row) -> bool:
    """Whether a release row read back from the disk cache has the shape `_releases` builds."""
    return (isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("hash"), str)
            and bool(HASH.fullmatch(row["hash"])) and isinstance(row.get("labels"), list)
            and isinstance(row.get("patch_url"), str) and row.get("english") in ("explicit", "region", ""))


def fetch_patches(url, suffixes, limit):
    """Download one RetroAchievements patch link; return its (name, bytes) patches.

    A zip yields every member with a patch suffix; the caller decides which
    one, if any, produces the expected output. Nothing is written to disk.
    """
    data = _download_patch(url)
    if data[:4] == b"PK\x03\x04":
        found, total = [], 0
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = [info for info in archive.infolist() if not info.is_dir()
                           and Path(info.filename.replace("\\", "/")).suffix.lower() in suffixes]
                for info in members[:_PATCH_MEMBERS]:
                    if not 0 < info.file_size <= limit or total + info.file_size > 2 * PATCH_DOWNLOAD_LIMIT:
                        continue
                    try:
                        with archive.open(info) as member:
                            blob = member.read(limit + 1)
                    except (RuntimeError, NotImplementedError, zipfile.BadZipFile, OSError, zlib.error, EOFError):
                        continue  # encrypted, unsupported or corrupt member
                    if 0 < len(blob) <= limit:
                        total += len(blob)
                        found.append((Path(info.filename.replace("\\", "/")).name, blob))
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid patch archive") from exc
        return found
    name = Path(urlsplit(url).path).name
    if Path(name).suffix.lower() in suffixes and 0 < len(data) <= limit:
        return [(name, data)]
    return []


def _cut(sock):
    """End a patch download's socket at its deadline, interrupting a read in progress."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


#: Seconds one patch download may take, redirects included.
PATCH_DEADLINE = 30


def _download_patch(url):
    """GET a patch link, following at most two redirects inside the patch repository.

    The whole download, redirects included, gets PATCH_DEADLINE seconds. Every
    connect and read waits at most what is left, a body finished late is
    refused, and a timer shuts the socket at the deadline, so a server that
    drips headers or chunk framing cannot hold a single read open past it.
    """
    deadline = time.monotonic() + PATCH_DEADLINE

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("Patch download exceeds time budget")
        return min(10.0, left)

    for _ in range(3):
        if not patch_source(url):
            raise ValueError("Patch link is outside RetroAchievements' patch repository")
        parts = urlsplit(url)
        connection = http.client.HTTPSConnection(parts.hostname, timeout=remaining())
        watchdog = None
        try:
            if callable(getattr(connection, "connect", None)):
                connection.connect()
            # Kept here: http.client lets go of the socket once the response owns it.
            sock = getattr(connection, "sock", None)
            if sock is not None:
                watchdog = threading.Timer(max(0.0, deadline - time.monotonic()), _cut, (sock,))
                watchdog.daemon = True
                watchdog.start()
            connection.request("GET", parts.path + (f"?{parts.query}" if parts.query else ""),
                               headers={"User-Agent": "ROMarr (RetroAchievements patch)"})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.getheader("Location") or "")
                    continue
                if response.status != 200:
                    raise ValueError("Patch download failed")
                data = bytearray()
                while True:
                    left = remaining()
                    # A body read to its length closes the response and, with
                    # `Connection: close`, its socket; only the EOF read is left.
                    if sock is not None and not response.isclosed():
                        sock.settimeout(left)
                    chunk = response.read1(65536)
                    if not chunk:
                        remaining()
                        return bytes(data)
                    if len(data) + len(chunk) > PATCH_DOWNLOAD_LIMIT:
                        raise ValueError("Patch download exceeds size budget")
                    data.extend(chunk)
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise ValueError("Patch download exceeds time budget") from None
            raise
        finally:
            if watchdog is not None:
                watchdog.cancel()
            connection.close()
    raise ValueError("Too many patch redirects")
