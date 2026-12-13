"""What kind of disc a CHD holds, read from its own header.

chdman decompresses a CHD with a different command per media type:
`extractcd` for CD and GD-ROM images, `extractdvd` for DVDs, `extracthd` for
hard disks, `extractld` for LaserDiscs and `extractraw` for a CHD with no
media metadata. Asking for the wrong one fails the job, so the batch has to
know which kind it holds before it submits anything.

The answer is in the file. Every CHD (MAME's format, versions 3 to 5) starts
with a header that gives the offset of a chain of metadata entries, and each
entry carries a four-character tag naming the media: `CHT2` for a CD track,
`DVD ` for a DVD, `GDDD` for hard-disk geometry and so on. Only the header
and the entry headers are read, a few hundred bytes from a file that may be
tens of gigabytes.
"""

from __future__ import annotations

import struct
from pathlib import Path

#: The eight bytes every CHD starts with.
CHD_MAGIC = b"MComprHD"

#: Media kinds `chd_media` reports.
CD = "cd"
GDROM = "gd"
DVD = "dvd"
HARD_DISK = "hd"
LASERDISC = "ld"
RAW = "raw"

#: Metadata tag -> media kind. Tags not listed here (hard-disk ident, PCMCIA
#: CIS and the like) describe a disc further but do not name its kind.
_KIND_BY_TAG: dict[bytes, str] = {
    b"CHCD": CD, b"CHTR": CD, b"CHT2": CD,
    b"CHGT": GDROM, b"CHGD": GDROM,
    b"DVD ": DVD,
    b"GDDD": HARD_DISK,
    b"AVAV": LASERDISC, b"AVLD": LASERDISC,
}

#: Offset of the 64-bit metadata offset in the header, by CHD version.
_META_OFFSET_AT = {3: 36, 4: 36, 5: 48}

#: The metadata chain is a linked list inside the file. A real CHD has a
#: handful of entries (one per CD track, 99 at most); anything longer is a
#: damaged or hostile file, and the walk stops rather than loop.
_MAX_ENTRIES = 256

#: chdman's decompression mode for each media kind.
_EXTRACT_MODE = {
    CD: "extractcd",
    GDROM: "extractcd",
    DVD: "extractdvd",
    HARD_DISK: "extracthd",
    LASERDISC: "extractld",
    RAW: "extractraw",
}

#: What a CHD that cannot be read is sent as: the mode used before media
#: kinds were read, so an unreadable file fails at the service with the
#: service's own error rather than being dropped here without a word.
DEFAULT_EXTRACT_MODE = "extractcd"


def chd_media(path: str | Path) -> str:
    """The media kind of the CHD at `path`, or "" when it cannot be told.

    "" covers a file that is not a CHD, a version this does not know, a
    metadata chain that runs off the end of the file, and metadata whose tags
    name no kind. A CHD with a valid header and no metadata at all is `raw`:
    that is what `chdman createraw` writes.
    """
    try:
        with open(path, "rb") as handle:
            return _read_media(handle)
    except OSError:
        return ""


def chd_raw_sha1(path: str | Path) -> str:
    """Return the 40-char lowercase hex rawsha1 from a CHD v5 header, or '' if unavailable.

    In CHD v5 (MAME's chd.h), the 20-byte uncompressed data SHA-1 sits at
    header offset 64..84. For DVD CHDs (e.g. Redump PS2), this matches the
    raw ISO SHA-1 in Redump DATs without decompressing the file.
    """
    try:
        with open(path, "rb") as handle:
            header = handle.read(84)
    except OSError:
        return ""
    if len(header) < 84 or not header.startswith(CHD_MAGIC):
        return ""
    version = struct.unpack(">I", header[12:16])[0]
    if version != 5:
        return ""
    raw = header[64:84]
    if raw == b"\x00" * 20:
        return ""
    return raw.hex()


def extract_mode_for_chd(path: str | Path) -> str:
    """The chdman mode that decompresses the CHD at `path`."""
    return _EXTRACT_MODE.get(chd_media(path), DEFAULT_EXTRACT_MODE)


def _hash_file_sha1(path: Path) -> str:
    import hashlib

    h = hashlib.sha1()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_extracted_cue_tracks(cue_path: Path) -> list[tuple[Path, bool]]:
    """Return list of (track_path, is_data_track) from a chdman-extracted .cue file."""
    import re

    tracks: list[tuple[Path, bool]] = []
    cur_file: Path | None = None
    cur_is_data = False
    try:
        lines = cue_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return tracks
    for raw in lines:
        line = raw.strip()
        m_file = re.match(r'^FILE\s+(?:"([^"]+)"|(\S+))', line, re.IGNORECASE)
        if m_file:
            if cur_file is not None:
                tracks.append((cur_file, cur_is_data))
            ref = (m_file.group(1) or m_file.group(2) or "").strip()
            cur_file = cue_path.parent / Path(ref).name
            cur_is_data = False
            continue
        m_trk = re.match(r"^TRACK\s+\d+\s+(\S+)", line, re.IGNORECASE)
        if m_trk and cur_file is not None:
            mode = m_trk.group(1).upper()
            if "MODE" in mode or mode.startswith("DATA"):
                cur_is_data = True
    if cur_file is not None:
        tracks.append((cur_file, cur_is_data))
    return tracks


def verify_cd_or_gd_chd(path: str | Path, dats, *, timeout: int = 300):
    """Deep-verify a CD or GD-ROM CHD per track via chdman extractcd.

    Returns (Match, digest_dict). For Dreamcast GD-ROM CHDs built from .gdi
    sources, audio pregap (150 frames) and last-track length (225 frames) often
    differ from Redump .cue layouts even when the data tracks match; when all
    data tracks match the same DAT game, returns VERIFIED with
    detail='verified (data tracks)'.
    """
    import shutil
    import subprocess
    import tempfile
    from .dat import UNKNOWN, VERIFIED, Match

    chd_path = Path(path)
    media = chd_media(chd_path)
    if media not in (CD, GDROM):
        return Match(UNKNOWN, detail="not a CD/GD-ROM CHD"), {}
    chdman = shutil.which("chdman")
    if not chdman:
        return Match(UNKNOWN, detail="chdman unavailable for CD/GD CHD verification"), {}
    if dats is None or not getattr(dats, "dats", None):
        return Match(UNKNOWN, detail="no DATs loaded"), {}

    with tempfile.TemporaryDirectory(prefix="romarr-chd-verify-") as tmp:
        cue_out = Path(tmp) / "disc.cue"
        try:
            proc = subprocess.run(
                [chdman, "extractcd", "-i", str(chd_path), "-o", str(cue_out)],
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return Match(UNKNOWN, detail=f"chdman timed out after {timeout}s"), {}
        except OSError as exc:
            return Match(UNKNOWN, detail=f"chdman error: {exc}"), {}
        if proc.returncode != 0 or not cue_out.is_file():
            return Match(UNKNOWN, detail="chdman extractcd failed"), {}

        tracks = _parse_extracted_cue_tracks(cue_out)
        if not tracks:
            return Match(UNKNOWN, detail="no tracks found in extracted cue"), {}

        all_matched: list[tuple[str, str, str]] = []
        data_total = 0
        data_matched: list[tuple[str, str, str]] = []
        first_sha = ""
        for trk_path, is_data in tracks:
            if not trk_path.is_file():
                continue
            sha = _hash_file_sha1(trk_path)
            if not first_sha:
                first_sha = sha
            m = dats.lookup(sha1=sha)
            if is_data:
                data_total += 1
            if m.status == VERIFIED:
                all_matched.append((m.game or "", m.dat or "", sha))
                if is_data:
                    data_matched.append((m.game or "", m.dat or "", sha))

        existing_tracks = sum(1 for p, _ in tracks if p.is_file())
        if existing_tracks > 0 and len(all_matched) == existing_tracks:
            game, dat_name, sha = all_matched[0]
            return Match(VERIFIED, game=game, dat=dat_name, detail="verified (all tracks via chdman)"), {"sha1": sha}

        if data_total > 0 and len(data_matched) == data_total:
            games = {g for g, _, _ in data_matched if g}
            if len(games) == 1:
                game, dat_name, sha = data_matched[0]
                return Match(VERIFIED, game=game, dat=dat_name, detail="verified (data tracks)"), {"sha1": sha}

        if first_sha:
            return Match(UNKNOWN, detail=f"tracks extracted ({len(all_matched)}/{existing_tracks} matched), no full DAT match"), {"sha1": first_sha}
        return Match(UNKNOWN, detail="no readable tracks in CHD"), {}


def _read_media(handle) -> str:
    """Walk the header and metadata chain of an open CHD."""
    header = handle.read(64)
    if len(header) < 16 or not header.startswith(CHD_MAGIC):
        return ""
    version = struct.unpack(">I", header[12:16])[0]
    at = _META_OFFSET_AT.get(version)
    if at is None or len(header) < at + 8:
        return ""
    offset = struct.unpack(">Q", header[at:at + 8])[0]
    if offset == 0:
        return RAW
    handle.seek(0, 2)
    size = handle.tell()
    seen: set[int] = set()
    for _ in range(_MAX_ENTRIES):
        if offset == 0:
            return ""
        if offset in seen or offset + 16 > size:
            return ""
        seen.add(offset)
        handle.seek(offset)
        entry = handle.read(16)
        if len(entry) < 16:
            return ""
        kind = _KIND_BY_TAG.get(entry[:4])
        if kind:
            return kind
        offset = struct.unpack(">Q", entry[8:16])[0]
    return ""
