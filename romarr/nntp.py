"""Pure-Python standalone Usenet (NNTP / NZB / yEnc) download engine.

Allows ROMarr to fetch NZB releases over NNTP / NNTPS directly with zero external
binaries or daemons (no SABnzbd, NZBGet, or `nntplib` stdlib dependency, which
was removed in Python 3.13). Handles concurrent multi-socket segment downloads,
yEnc decoding with CRC32 verification, atomic `.partial` file assembly, and
permanent missing-article (`430`) retirement via `failed_jobs()`.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import logging
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from .mdm import (
    _MdmLedger,
    _close_response,
    _safe_name,
    clear_job_control,
    register_job_control,
    set_job_future,
    stop_job,
)

log = logging.getLogger(__name__)

MAX_NZB_BYTES = 32 * 1024 * 1024

_QUOTED_SUBJECT_RE = re.compile(r'"([^"]+)"')
_KNOWN_EXT_PATTERN = (
    r"(?:zip|7z|rar|tar|gz|bz2|xz|zst|iso|chd|rvz|gcz|wux|wua|wbfs|cso|pbp|pkg|vpk|"
    r"nsp|xci|nsz|cia|3ds|cci|nds|sfc|smc|nes|gb|gbc|gba|n64|z64|v64|bin|cue|gdi|"
    r"cdi|mds|mdf|img|ccd|xiso|rom|exe|msi|par2|sfv|nfo|nzb|rev|"
    r"[r-z][0-9]{2}|[0-9]{3})"
)
_FILE_EXT_RE = re.compile(
    rf"([^\s/\\]+\.{_KNOWN_EXT_PATTERN}"
    r"(?:\.(?:[0-9]{2,4}|[r-z][0-9]{2}|rev))?)(?=\s|$)",
    re.I,
)
_HAS_KNOWN_EXT_RE = re.compile(
    rf"\.{_KNOWN_EXT_PATTERN}(?:\.(?:[0-9]{2,4}|[r-z][0-9]{2}|rev))?$",
    re.I,
)
_YENC_KV_RE = re.compile(r"\b([a-z0-9_]+)=([^\s]+)", re.I)
_ENTITY_OR_DOCTYPE_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.I)
_PAR2_MAGIC = b"PAR2\x00PKT"
_PAR2_FILE_DESC = b"PAR 2.0\x00FileDesc"
_MAX_UNPACK_PASSES = 2
_MAX_UNPACK_FILES = 10_000
_MAX_UNPACK_MEMBER_BYTES = 32 * 1024 * 1024 * 1024  # 32 GiB per extracted file
_MAX_UNPACK_TOTAL_BYTES = 64 * 1024 * 1024 * 1024   # 64 GiB per Usenet job
_USENET_CLEANUP_SUFFIXES = (".par2", ".sfv", ".rev")


def _md5_head(path: Path, limit: int = 16384) -> bytes:
    """Return the MD5 digest of the first `limit` bytes (PAR2 16k verification hash)."""
    digest = hashlib.md5(usedforsecurity=False)  # NOSONAR - PAR2 spec mandates MD5 for FileDesc matching
    with open(path, "rb") as fh:
        digest.update(fh.read(limit))
    return digest.digest()


def _md5_file(path: Path) -> bytes:
    """Return the full MD5 digest of `path` (PAR2 file identification hash)."""
    digest = hashlib.md5(usedforsecurity=False)  # NOSONAR - PAR2 spec mandates MD5 for FileDesc matching
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
    return digest.digest()


def _parse_par2_file_descriptions(par2_path: Path) -> list[tuple[int, bytes, bytes, str]]:
    """Extract `(file_len, md5_16k, md5_full, safe_filename)` from PAR2 FileDesc packets."""
    entries: list[tuple[int, bytes, bytes, str]] = []
    try:
        file_size = par2_path.stat().st_size
        with open(par2_path, "rb") as fh:
            pos = 0
            while pos + 64 <= file_size:
                fh.seek(pos)
                header = fh.read(64)
                if len(header) < 64:
                    break
                if header[:8] != _PAR2_MAGIC:
                    # Scan forward in 64 KiB windows for the next PAR2 packet magic.
                    idx = header.find(_PAR2_MAGIC, 1)
                    if idx > 0:
                        pos += idx
                        continue
                    fh.seek(pos + 56)
                    window = fh.read(65536)
                    if not window:
                        break
                    hit = window.find(_PAR2_MAGIC)
                    if hit < 0:
                        pos += 56 + max(1, len(window) - 7)
                        continue
                    pos += 56 + hit
                    continue
                pkt_len = struct.unpack("<Q", header[8:16])[0]
                if pkt_len < 64 or pkt_len % 4 != 0 or pos + pkt_len > file_size:
                    pos += 8
                    continue
                if header[48:64] == _PAR2_FILE_DESC and 120 < pkt_len <= 65536:
                    body = fh.read(pkt_len - 64)
                    if len(body) == pkt_len - 64:
                        md5_full = body[16:32]
                        md5_16k = body[32:48]
                        target_len = struct.unpack("<Q", body[48:56])[0]
                        raw_name = body[56:].rstrip(b"\x00").decode("utf-8", errors="replace")
                        leaf = os.path.basename(raw_name.replace("\\", "/")).strip()
                        clean = _safe_name(leaf, fallback="")
                        if clean:
                            entries.append((target_len, md5_16k, md5_full, clean))
                pos += pkt_len
    except OSError:
        return entries
    return entries


def deobfuscate_par2(job_dir: Path) -> int:
    """Rename obfuscated Usenet files in `job_dir` using PAR2 FileDesc packets."""
    root = job_dir.resolve()
    by_head: dict[tuple[int, bytes], list[tuple[bytes, str]]] = {}
    for par2 in sorted(job_dir.glob("*.par2")) + sorted(job_dir.glob("*.PAR2")):
        if not par2.is_file() or par2.is_symlink():
            continue
        for target_len, md5_16k, md5_full, clean in _parse_par2_file_descriptions(par2):
            by_head.setdefault((target_len, md5_16k), []).append((md5_full, clean))
    if not by_head:
        return 0

    renamed = 0
    for item in sorted(job_dir.iterdir()):
        if not item.is_file() or item.is_symlink() or item.suffix.lower() == ".par2":
            continue
        try:
            size = item.stat().st_size
            head_hash = _md5_head(item)
        except OSError:
            continue
        candidates = by_head.get((size, head_hash))
        if not candidates:
            continue
        chosen = ""
        if len(candidates) == 1:
            chosen = candidates[0][1]
        else:
            try:
                full_hash = _md5_file(item)
            except OSError:
                continue
            for md5_full, clean in candidates:
                if md5_full == full_hash:
                    chosen = clean
                    break
        if not chosen or chosen == item.name:
            continue
        target = (job_dir / chosen).resolve()
        if not target.is_relative_to(root) or target.parent != root:
            continue
        if target.exists() and target != item.resolve():
            continue
        try:
            os.replace(item, target)
            renamed += 1
        except OSError:
            continue
    return renamed


def _unique_path(
    directory: Path,
    filename: str,
    *,
    reserved: set[str] | None = None,
) -> Path:
    """Return a non-colliding file/dir path inside `directory`."""
    res = reserved or set()
    candidate = directory / filename
    if not candidate.exists() and filename.lower() not in res:
        return candidate
    stem, dot, ext = filename.rpartition(".")
    counter = 2
    while True:
        alt = f"{stem}_{counter}.{ext}" if dot else f"{filename}_{counter}"
        candidate = directory / alt
        if not candidate.exists() and alt.lower() not in res:
            return candidate
        counter += 1


def _archive_bundle_dir_name(filename: str) -> str:
    """Derive a readable isolated subdirectory name from an archive volume name."""
    low = filename.lower()
    for pat in (r"\.part\d+\.rar$", r"\.(?:7z|zip|rar)\.\d{3}$", r"\.(?:rar|7z|zip|\d{3})$"):
        m = re.search(pat, low)
        if m:
            stem = filename[:m.start()].strip(" ._-")
            if stem:
                return _safe_name(stem, fallback="unpacked")
    return _safe_name(Path(filename).stem, fallback="unpacked")


def _has_incomplete_split_bundle(files: list[Path], matched: set[Path]) -> str:
    """Return an explanation if `files` holds leftover/gapped split archive volumes."""
    from .library import _rar_signature, _split_archive_kind

    leftovers: list[str] = []
    generic_numbered: dict[tuple[Path, str], list[tuple[int, Path]]] = {}
    for path in files:
        if path in matched:
            continue
        low = path.name.lower()
        if (re.fullmatch(r".+\.part\d+\.rar", low)
                or re.fullmatch(r".+\.[r-z]\d\d", low)
                or re.fullmatch(r".+\.(?:7z|zip|rar)\.\d{3}", low)
                or re.fullmatch(r".+\.z\d{2}", low)):
            leftovers.append(path.name)
            continue
        num_match = re.fullmatch(r"(.+)\.(\d{3})", low)
        if num_match:
            num = int(num_match.group(2))
            if num >= 1:
                generic_numbered.setdefault((path.parent, num_match.group(1)), []).append((num, path))
    for group in generic_numbered.values():
        group.sort(key=lambda item: item[0])
        first_num, first_path = group[0]
        if first_num == 1 and (_rar_signature(first_path) or _split_archive_kind(first_path)):
            nums = [n for n, _ in group]
            if nums != list(range(1, nums[-1] + 1)) or len(nums) > 1:
                leftovers.extend(p.name for _, p in group)
    if leftovers:
        sample = ", ".join(leftovers[:3])
        return (f"incomplete split archive bundle in Usenet download (missing companion "
                f"volume for {sample})")
    return ""


def _prepare_usenet_filenames(job_dir: Path) -> None:
    """Deobfuscate PAR2 names and sniff extensionless archive headers in `job_dir`."""
    from .library import _rar_signature, _split_archive_kind

    deobfuscate_par2(job_dir)
    top_files = [p for p in sorted(job_dir.iterdir())
                 if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]
    for item in top_files:
        if _HAS_KNOWN_EXT_RE.search(item.name):
            continue
        if _rar_signature(item):
            target = _unique_path(job_dir, f"{item.name}.rar")
            with suppress(OSError):
                os.replace(item, target)
        elif _split_archive_kind(item) == "7z":
            target = _unique_path(job_dir, f"{item.name}.7z")
            with suppress(OSError):
                os.replace(item, target)
        elif _split_archive_kind(item) == "zip":
            target = _unique_path(job_dir, f"{item.name}.zip")
            with suppress(OSError):
                os.replace(item, target)


def _check_usenet_bundle_gaps(job_dir: Path) -> None:
    """Raise `ArticleMissingError` if `job_dir` holds any gapped split archive."""
    from .library import rar_sets, split_archive_sets

    files = [p for p in sorted(job_dir.rglob("*"))
             if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]
    rar_groups, rar_later = rar_sets(files)
    split_groups, split_later = split_archive_sets(files)
    matched = set(rar_groups) | rar_later | set(split_groups) | split_later
    gap_error = _has_incomplete_split_bundle(files, matched)
    if gap_error:
        raise ArticleMissingError(gap_error)


def _unpack_usenet_archives(
    job_dir: Path,
    cancel_ev: threading.Event | None = None,
    *,
    max_total_bytes: int = _MAX_UNPACK_TOTAL_BYTES,
    max_member_bytes: int = _MAX_UNPACK_MEMBER_BYTES,
) -> int:
    """Unpack RAR and split-archive Usenet bundles inside `job_dir` safely.

    Single `.zip` and `.7z` files are deliberately left intact so ROMarr's
    importer can inspect them with full platform knowledge (keeping `.zip`/`.7z`
    intact for Arcade/DOS/PS Vita while extracting them for cartridge/disc/PC).
    Enforces per-member and per-job expanded-byte budgets while streaming, keeps
    descriptor sibling names intact on collision via an isolated directory, and
    distinguishes local I/O failures (`NntpError`, not release fault) from
    corrupt/gapped/oversized archives (`ArticleMissingError`, release fault).
    Returns the number of archive sets unpacked.
    """
    from .library import (
        ArchiveSizeLimitError,
        MissingArchiveTool,
        is_safe_name,
        open_archive,
        rar_sets,
        split_archive_sets,
    )

    root = job_dir.resolve()
    _prepare_usenet_filenames(job_dir)

    unpacked_sets = 0
    total_extracted_bytes = 0
    for _pass in range(_MAX_UNPACK_PASSES):
        if cancel_ev is not None and cancel_ev.is_set():
            raise NntpError("cancelled by user")
        files = [p for p in sorted(job_dir.rglob("*"))
                 if p.is_file() and not p.is_symlink() and not p.name.startswith(".")]
        rar_groups, rar_later = rar_sets(files)
        split_groups, split_later = split_archive_sets(files)
        all_groups: list[tuple[Path, list[Path]]] = list(rar_groups.items()) + list(split_groups.items())
        matched = set(rar_groups) | rar_later | set(split_groups) | split_later
        gap_error = _has_incomplete_split_bundle(files, matched)
        if not all_groups:
            if gap_error:
                raise ArticleMissingError(gap_error)
            break

        extracted_any_this_pass = False
        for first, volumes in all_groups:
            if cancel_ev is not None and cancel_ev.is_set():
                raise NntpError("cancelled by user")
            try:
                stage = Path(tempfile.mkdtemp(prefix=".unpack-", dir=str(job_dir)))
            except OSError as err:
                raise NntpError(f"could not create unpack staging directory: {err}") from err
            stage_root = stage.resolve()
            try:
                source = open_archive(first, volumes)
                try:
                    members = source.names()
                    if len(members) > _MAX_UNPACK_FILES:
                        raise ArticleMissingError(
                            f"Usenet archive {first.name} exceeds {_MAX_UNPACK_FILES} member safety limit"
                        )
                    extracted = 0
                    for member in members:
                        if cancel_ev is not None and cancel_ev.is_set():
                            raise NntpError("cancelled by user")
                        norm = member.replace("\\", "/").lstrip("/")
                        if not norm or norm.endswith("/") or not is_safe_name(norm, stage_root):
                            continue
                        dest = (stage_root / norm).resolve()
                        if not dest.is_relative_to(stage_root) or dest == stage_root:
                            continue
                        remaining = max_total_bytes - total_extracted_bytes
                        if remaining <= 0:
                            raise ArchiveSizeLimitError(
                                f"Usenet archive {first.name} exceeded the {max_total_bytes}-byte job unpack limit"
                            )
                        member_cap = min(max_member_bytes, remaining)
                        try:
                            dest.parent.mkdir(parents=True, exist_ok=True)
                        except OSError as err:
                            raise NntpError(f"local write error while unpacking {first.name}: {err}") from err
                        written = source.copy(member, dest, max_bytes=member_cap)
                        if not isinstance(written, int):
                            written = dest.stat().st_size
                        total_extracted_bytes += written
                        if total_extracted_bytes > max_total_bytes:
                            raise ArchiveSizeLimitError(
                                f"Usenet archive {first.name} exceeded the {max_total_bytes}-byte job unpack limit"
                            )
                        extracted += 1
                    if extracted == 0:
                        raise ArticleMissingError(
                            f"Usenet archive {first.name} produced no extractable files "
                            "(it may be encrypted/password-protected or damaged)"
                        )
                finally:
                    source.close()

                # Move staged files into the volume's directory without breaking
                # intra-archive sibling references (CUE/BIN, GDI, playlists,
                # installers) or overwriting outer source volumes before cleanup:
                # if any extracted path or intermediate parent collides with an
                # existing file (including source volumes), isolate the ENTIRE
                # archive payload inside a dedicated subdirectory with all
                # relative names preserved.
                target_base = first.parent.resolve()
                if not target_base.is_relative_to(root):
                    raise NntpError("archive target escapes download directory")
                staged_files = [
                    p for p in sorted(stage.rglob("*"))
                    if p.is_file() and not p.is_symlink()
                ]
                has_collision = False
                for staged_file in staged_files:
                    rel = staged_file.relative_to(stage)
                    cand = (target_base / rel).resolve()
                    if not cand.is_relative_to(root):
                        continue
                    if cand.exists():
                        has_collision = True
                        break
                    for parent_rel in rel.parents:
                        if parent_rel == Path("."):
                            continue
                        cand_parent = (target_base / parent_rel).resolve()
                        if cand_parent.exists() and not cand_parent.is_dir():
                            has_collision = True
                            break
                    if has_collision:
                        break
                dest_root = (
                    _unique_path(target_base, _archive_bundle_dir_name(first.name))
                    if has_collision else target_base
                )
                try:
                    for staged_file in staged_files:
                        rel = staged_file.relative_to(stage)
                        final_dest = (dest_root / rel).resolve()
                        if not final_dest.is_relative_to(root):
                            continue
                        final_dest.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(staged_file, final_dest)
                except OSError as err:
                    raise NntpError(
                        f"local write error while placing unpacked files for {first.name}: {err}"
                    ) from err
                # Only remove the consumed archive volumes once extraction and placement succeeded.
                for vol in volumes:
                    with suppress(OSError):
                        vol.unlink(missing_ok=True)
                unpacked_sets += 1
                extracted_any_this_pass = True
            except MissingArchiveTool as err:
                raise NntpError(str(err)) from err
            except ArchiveSizeLimitError as err:
                raise ArticleMissingError(
                    f"Usenet archive unpack refused for {first.name}: {err}"
                ) from err
            except NntpError:
                raise
            except OSError as err:
                raise NntpError(
                    f"local filesystem error while unpacking {first.name}: {err}"
                ) from err
            except Exception as err:  # noqa: BLE001
                raise ArticleMissingError(
                    f"Usenet archive unpack failed for {first.name}: {err}"
                ) from err
            finally:
                shutil.rmtree(stage, ignore_errors=True)

        if not extracted_any_this_pass:
            break

    # Final completeness verification so an incomplete/gapped archive sitting
    # alongside a successfully unpacked set is never silently marked complete.
    _check_usenet_bundle_gaps(job_dir)

    if unpacked_sets > 0:
        for clutter in list(job_dir.rglob("*")):
            if (clutter.is_file() and not clutter.is_symlink()
                    and clutter.suffix.lower() in _USENET_CLEANUP_SUFFIXES):
                with suppress(OSError):
                    clutter.unlink(missing_ok=True)
    return unpacked_sets


class NntpError(RuntimeError):
    """Base NNTP / NZB error."""


class NntpAuthError(NntpError):
    """Raised when NNTP server rejects credentials."""


class ArticleMissingError(NntpError):
    """Raised on permanent 430/423 missing articles or corrupt yEnc CRCs."""


@dataclass(frozen=True)
class NzbSegment:
    """Single article segment referenced inside an NZB file entry."""

    number: int
    size: int
    message_id: str


@dataclass(frozen=True)
class NzbFile:
    """Parsed NZB `<file>` entry grouping Usenet groups and sorted segments."""

    subject: str
    filename: str
    groups: tuple[str, ...]
    segments: tuple[NzbSegment, ...]


@dataclass(frozen=True)
class YencPart:
    """Decoded yEnc single-part or multi-part payload and byte-range metadata."""

    name: str
    data: bytes
    begin: int
    end: int
    part: int
    total: int
    expected_crc32: int | None
    file_size: int = 0


def _strip_ns(tag: str) -> str:
    """Return lowercase XML element local name with any namespace URI stripped."""
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _subject_filename(subject: str, index: int) -> str:
    """Extract a sanitized filename (including split archive suffixes) from an NZB subject."""
    text = str(subject or "").strip()
    quoted = _QUOTED_SUBJECT_RE.findall(text)
    if quoted:
        return _safe_name(quoted[-1], fallback=f"file-{index}.bin")
    match = _FILE_EXT_RE.search(text)
    if match:
        return _safe_name(match.group(1), fallback=f"file-{index}.bin")
    return _safe_name(text, fallback=f"file-{index}.bin")


def parse_nzb(xml_payload: bytes | str) -> list[NzbFile]:
    """Parse an `.nzb` XML document into sorted file & segment descriptors."""
    if isinstance(xml_payload, bytes):
        raw_text = xml_payload.decode("utf-8", errors="replace")
    else:
        raw_text = str(xml_payload or "")
    stripped = raw_text.lstrip("\ufeff \t\r\n")
    if not stripped:
        raise NntpError("empty NZB payload")
    if _ENTITY_OR_DOCTYPE_RE.search(stripped[:4096]):
        # Allow harmless NZB DOCTYPE without any <!ENTITY declarations, reject ENTITY bombs.
        if re.search(r"<!ENTITY\b", stripped, re.I):
            raise NntpError("unsafe DOCTYPE/ENTITY declaration in NZB")

    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as err:
        raise NntpError(f"invalid NZB XML: {err}") from err

    if _strip_ns(root.tag) != "nzb":
        raise NntpError("uploaded document is not an <nzb> root element")

    files: list[NzbFile] = []
    seen_names: set[str] = set()
    for idx, elem in enumerate(root, start=1):
        if _strip_ns(elem.tag) != "file":
            continue
        subject = str(elem.attrib.get("subject") or "")
        base_name = _subject_filename(subject, idx)
        candidate = base_name
        counter = 2
        while candidate.lower() in seen_names:
            stem, dot, ext = base_name.rpartition(".")
            candidate = f"{stem}_{counter}.{ext}" if dot else f"{base_name}_{counter}"
            counter += 1
        seen_names.add(candidate.lower())

        groups: list[str] = []
        segments: list[NzbSegment] = []
        for child in elem:
            ctag = _strip_ns(child.tag)
            if ctag == "groups":
                for g in child:
                    if _strip_ns(g.tag) == "group" and g.text and g.text.strip():
                        groups.append(g.text.strip())
            elif ctag == "segments":
                for seg in child:
                    if _strip_ns(seg.tag) != "segment":
                        continue
                    msg_id = (seg.text or "").strip().strip("<>")
                    if not msg_id:
                        continue
                    try:
                        number = int(seg.attrib.get("number") or len(segments) + 1)
                    except ValueError:
                        number = len(segments) + 1
                    try:
                        seg_bytes = int(seg.attrib.get("bytes") or 0)
                    except ValueError:
                        seg_bytes = 0
                    segments.append(NzbSegment(
                        number=number,
                        size=max(0, seg_bytes),
                        message_id=f"<{msg_id}>",
                    ))
        if not segments:
            continue
        segments.sort(key=lambda s: s.number)
        files.append(NzbFile(
            subject=subject,
            filename=candidate,
            groups=tuple(groups),
            segments=tuple(segments),
        ))

    if not files:
        raise NntpError("NZB contains no downloadable segments")
    return files


def _parse_yenc_params(line: str) -> dict[str, str]:
    """Parse `key=value` tokens from a `=ybegin`, `=ypart`, or `=yend` line."""
    out: dict[str, str] = {}
    name_idx = line.find(" name=")
    head = line[:name_idx] if name_idx >= 0 else line
    for key, val in _YENC_KV_RE.findall(head):
        out[key.lower()] = val
    if name_idx >= 0:
        out["name"] = line[name_idx + 6:].strip()
    return out


def decode_yenc(lines: list[bytes]) -> YencPart:
    """Decode dot-unstuffed yEnc article body lines and verify CRC32."""
    ybegin: dict[str, str] = {}
    ypart: dict[str, str] = {}
    yend: dict[str, str] = {}
    in_body = False
    decoded = bytearray()

    for raw in lines:
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"=ybegin "):
            ybegin = _parse_yenc_params(line[8:].decode("latin1"))
            in_body = True
            continue
        if not in_body:
            continue
        if line.startswith(b"=ypart "):
            ypart = _parse_yenc_params(line[7:].decode("latin1"))
            continue
        if line.startswith(b"=yend "):
            yend = _parse_yenc_params(line[6:].decode("latin1"))
            break

        i = 0
        n = len(line)
        while i < n:
            b = line[i]
            if b == 0x3D and i + 1 < n:  # '=' escape marker
                i += 1
                c = line[i]
                decoded.append((c - 64 - 42) & 0xFF)
            else:
                decoded.append((b - 42) & 0xFF)
            i += 1

    if not ybegin or not yend:
        raise ArticleMissingError("article is missing yEnc header or trailer")

    payload = bytes(decoded)
    expected_size_str = yend.get("size")
    if expected_size_str:
        try:
            expected_size = int(expected_size_str)
            if len(payload) != expected_size:
                raise ArticleMissingError(
                    f"yEnc size mismatch: expected {expected_size}, got {len(payload)}"
                )
        except ValueError as err:
            raise ArticleMissingError("invalid yEnc size trailer") from err

    file_size = 0
    header_size_str = ybegin.get("size")
    if header_size_str:
        try:
            file_size = int(header_size_str)
        except ValueError as err:
            raise ArticleMissingError("invalid yEnc header size") from err
        if file_size < 0:
            raise ArticleMissingError("invalid yEnc header size")

    part_num = int(ybegin.get("part") or 0)
    total_parts = int(ybegin.get("total") or (1 if not part_num else 0))
    begin = int(ypart.get("begin") or 1)
    end = int(ypart.get("end") or len(payload))
    if ypart and (begin < 1 or end < begin or (end - begin + 1) != len(payload)):
        raise ArticleMissingError("yEnc part range does not match payload size")

    crc_hex = yend.get("pcrc32") if ypart else (yend.get("crc32") or yend.get("pcrc32"))
    expected_crc: int | None = None
    if crc_hex:
        try:
            expected_crc = int(crc_hex, 16)
        except ValueError as err:
            raise ArticleMissingError(f"invalid yEnc CRC32 {crc_hex!r}") from err
        actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise ArticleMissingError(
                f"yEnc CRC32 mismatch: expected {expected_crc:08x}, got {actual_crc:08x}"
            )

    return YencPart(
        name=ybegin.get("name") or "",
        data=payload,
        begin=begin,
        end=end,
        part=part_num,
        total=total_parts,
        expected_crc32=expected_crc,
        file_size=file_size or len(payload),
    )


class NntpConnection:
    """Minimal RFC 3977 NNTP/NNTPS client with explicit auth and dot-unstuffing."""

    def __init__(
        self,
        host: str,
        port: int = 563,
        *,
        use_ssl: bool = True,
        verify_tls: bool = True,
        tls_ca_file: str = "",
        username: str = "",
        password: str = "",
        timeout: int = 30,
    ):
        self.host = str(host or "").strip()
        self.port = int(port or (563 if use_ssl else 119))
        self.use_ssl = bool(use_ssl)
        self.verify_tls = bool(verify_tls)
        self.tls_ca_file = str(tls_ca_file or "").strip()
        self.username = str(username or "")
        self.password = str(password or "")
        self.timeout = max(2, int(timeout or 30))
        self._sock: socket.socket | ssl.SSLSocket | None = None
        self._reader = None

    def connect(self) -> str:
        """Open TCP/TLS socket to the NNTP server and authenticate if credentials are set."""
        ctx = None
        if self.use_ssl:
            if not self.verify_tls:
                raise NntpError("TLS certificate verification is required. Enable it and configure a trusted CA file if needed.")
            ctx = ssl.create_default_context(cafile=self.tls_ca_file or None)
            system_minimum = ctx.minimum_version
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            if system_minimum > ctx.minimum_version:
                ctx.minimum_version = system_minimum
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if ctx is not None:
            try:
                sock: socket.socket | ssl.SSLSocket = ctx.wrap_socket(
                    raw, server_hostname=self.host,
                )
            except Exception:
                raw.close()
                raise
        else:
            sock = raw
        sock.settimeout(self.timeout)
        self._sock = sock
        self._reader = sock.makefile("rb")
        banner = self._readline()
        if not banner.startswith(("200", "201")):
            raise NntpError(f"unexpected NNTP greeting: {banner}")
        if self.username:
            self._authenticate()
        return banner

    def close(self) -> None:
        """Send QUIT and close the NNTP socket and buffered reader safely."""
        if self._sock is not None:
            try:
                self._sock.sendall(b"QUIT\r\n")
            except OSError:
                pass
            if self._reader is not None:
                try:
                    self._reader.close()
                except OSError:
                    pass
            try:
                self._sock.close()
            except OSError:
                pass
        self._reader = None
        self._sock = None

    def _readline(self) -> str:
        assert self._reader is not None
        line = self._reader.readline(1024 * 64)
        if not line:
            raise NntpError("NNTP connection closed unexpectedly")
        return line.rstrip(b"\r\n").decode("utf-8", errors="replace")

    def _command(self, cmd: str) -> str:
        assert self._sock is not None
        if "\r" in cmd or "\n" in cmd:
            raise ValueError("unsafe control characters in NNTP command")
        self._sock.sendall(cmd.encode("utf-8") + b"\r\n")
        return self._readline()

    def _authenticate(self) -> None:
        resp = self._command(f"AUTHINFO USER {self.username}")
        if resp.startswith("281"):
            return
        if not resp.startswith("381"):
            raise NntpAuthError(f"NNTP username rejected: {resp}")
        resp2 = self._command(f"AUTHINFO PASS {self.password}")
        if not resp2.startswith("281"):
            raise NntpAuthError(f"NNTP password rejected: {resp2}")

    def _read_multiline(self) -> list[bytes]:
        assert self._reader is not None
        lines: list[bytes] = []
        while True:
            raw = self._reader.readline(1024 * 256)
            if not raw:
                raise NntpError("NNTP stream ended before terminator")
            stripped = raw.rstrip(b"\r\n")
            if stripped == b".":
                break
            if raw.startswith(b".."):
                raw = raw[1:]
            lines.append(raw)
        return lines

    def fetch_body(self, message_id: str) -> list[bytes]:
        """Fetch raw unstuffed body lines for a single article Message-ID."""
        msg = str(message_id or "").strip()
        if not msg.startswith("<"):
            msg = f"<{msg}>"
        status = self._command(f"BODY {msg}")
        if status.startswith("222"):
            return self._read_multiline()
        if status.startswith(("500", "502")):
            status = self._command(f"ARTICLE {msg}")
            if status.startswith("220"):
                all_lines = self._read_multiline()
                for idx, line in enumerate(all_lines):
                    if line in (b"\r\n", b"\n", b""):
                        return all_lines[idx + 1:]
                return all_lines
        if status.startswith(("430", "423", "411")):
            raise ArticleMissingError(f"article unavailable ({msg}): {status}")
        if status.startswith(("480", "481", "482")):
            raise NntpAuthError(f"NNTP authentication required/failed: {status}")
        raise NntpError(f"NNTP fetch failed ({msg}): {status}")


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """Return normalized `(scheme, hostname, port)` for an HTTP(S) URL without userinfo."""
    try:
        parts = urlsplit(str(url or "").strip())
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        port = parts.port or (443 if scheme == "https" else 80)
        return scheme, parts.hostname.lower(), port
    except ValueError:
        return None


@dataclass(frozen=True)
class BuiltinNzbConfig:
    """Connection and storage settings for `BuiltinNzbClient`."""

    host: str = ""
    port: int = 563
    use_ssl: bool = True
    verify_tls: bool = True
    tls_ca_file: str = ""
    username: str = ""
    password: str = ""
    connections: int = 8
    save_path: str = "/downloads/usenet"
    category: str = "romarr"
    timeout: int = 30
    allowed_origins: tuple[str, ...] = ()

    @property
    def base_url(self) -> str:
        """Return the formatted `nntp(s)://host:port` identifier string."""
        clean = str(self.host or "").strip()
        if not clean:
            return ""
        scheme = "nntps" if self.use_ssl else "nntp"
        return f"{scheme}://{clean}:{int(self.port or (563 if self.use_ssl else 119))}"


class BuiltinNzbClient:
    """Standalone built-in Usenet/NZB download client speaking raw NNTP."""

    protocol = "usenet"
    name = "Standalone Usenet (NNTP)"
    TAKES_NAME = True

    def __init__(
        self,
        config: BuiltinNzbConfig,
        *,
        session: requests.Session | None = None,
        allowed_origins: Iterable[str] = (),
    ):
        self._config = config
        self._session = session or requests.Session()
        self._save_path = str(config.save_path or "").strip()
        self._connections = max(1, min(32, int(config.connections or 8)))
        self._static_origins = tuple(
            str(u).strip() for u in (*config.allowed_origins, *allowed_origins) if str(u).strip()
        )
        self.allowed_origins_provider: Callable[[], Iterable[str]] | None = None
        self.malware_scan_enabled_provider: Callable[[], bool] | None = None
        self._ledger = _MdmLedger(Path(self._save_path or ".") / ".romarr-builtin-nzb.json")
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="romarr-nzb-job",
        )
        self._conn_cond = threading.Condition()
        self._idle_conns: list[NntpConnection] = []
        self._leased_conns = 0
        self._active_jobs = 0
        self._added = threading.local()
        self.detail = ""

    @property
    def last_job_id(self) -> str:
        return str(getattr(self._added, "job_id", "") or "")

    @last_job_id.setter
    def last_job_id(self, value: str) -> None:
        self._added.job_id = str(value or "")

    @property
    def last_error(self) -> str:
        return str(getattr(self._added, "error", "") or "")

    @last_error.setter
    def last_error(self, value: str) -> None:
        self._added.error = str(value or "")

    @property
    def unrecorded(self) -> str:
        """Why the last `add` on this thread could not note its job, or "". Not the release's fault."""
        return self._ledger.unrecorded

    #: The GrabRefusal from the last `add` on this thread, or None: the
    #: indexer's HTTP error or Newznab error document, as for SABnzbd.
    @property
    def last_refusal(self):
        return getattr(self._added, "refusal", None)

    #: Whether the last `add` on this thread fetched its NZB from a URL.
    @property
    def last_fetched_nzb(self) -> bool:
        return getattr(self._added, "fetched", False)

    def _refused(self, refusal) -> NntpError:
        """Keep the indexer's refusal for the grab; the error to raise for it."""
        self._added.refusal = refusal
        log.warning("standalone usenet: %s", refusal.detail)
        return NntpError(refusal.detail)

    @property
    def configured(self) -> bool:
        """Whether both NNTP host and destination save directory are configured."""
        return bool(str(self._config.host or "").strip() and self._save_path)

    def _new_conn(self) -> NntpConnection:
        return NntpConnection(
            self._config.host,
            port=self._config.port,
            use_ssl=self._config.use_ssl,
            verify_tls=self._config.verify_tls,
            tls_ca_file=self._config.tls_ca_file,
            username=self._config.username,
            password=self._config.password,
            timeout=self._config.timeout,
        )

    def _borrow_conn(self, cancel_ev: threading.Event) -> NntpConnection:
        """Acquire an NNTP socket within the shared cross-job connection budget."""
        need_connect = False
        conn: NntpConnection | None = None
        with self._conn_cond:
            while True:
                if cancel_ev.is_set():
                    raise NntpError("cancelled by user")
                if self._idle_conns:
                    conn = self._idle_conns.pop()
                    self._leased_conns += 1
                    break
                if (self._leased_conns + len(self._idle_conns)) < self._connections:
                    self._leased_conns += 1
                    need_connect = True
                    break
                self._conn_cond.wait(timeout=0.2)
        if not need_connect:
            assert conn is not None
            return conn
        conn = self._new_conn()
        try:
            conn.connect()
        except Exception:
            conn.close()
            with self._conn_cond:
                self._leased_conns = max(0, self._leased_conns - 1)
                self._conn_cond.notify_all()
            raise
        return conn

    def _release_conn(self, conn: NntpConnection | None, *, reusable: bool) -> None:
        """Return a healthy NNTP socket to the pool or close and free its slot."""
        if conn is None:
            return
        with self._conn_cond:
            self._leased_conns = max(0, self._leased_conns - 1)
            if reusable and (self._leased_conns + len(self._idle_conns)) < self._connections:
                self._idle_conns.append(conn)
                conn_to_close = None
            else:
                conn_to_close = conn
            self._conn_cond.notify_all()
        if conn_to_close is not None:
            conn_to_close.close()

    def _drain_idle_conns(self) -> None:
        """Close idle pooled NNTP connections once no jobs remain active."""
        to_close: list[NntpConnection] = []
        with self._conn_cond:
            if self._active_jobs == 0 and self._leased_conns == 0 and self._idle_conns:
                to_close = list(self._idle_conns)
                self._idle_conns.clear()
        for conn in to_close:
            conn.close()

    def _allowed_origin_keys(self) -> set[tuple[str, str, int]]:
        origins: list[str] = list(self._static_origins)
        if callable(self.allowed_origins_provider):
            try:
                origins.extend(str(u).strip() for u in self.allowed_origins_provider() if str(u).strip())
            except Exception:  # noqa: BLE001
                pass
        keys: set[tuple[str, str, int]] = set()
        for origin in origins:
            k = _origin_key(origin)
            if k is not None:
                keys.add(k)
        return keys

    def _is_allowed_nzb_url(self, url: str) -> bool:
        target = _origin_key(url)
        if target is None:
            return False
        return target in self._allowed_origin_keys()

    @staticmethod
    def _read_bounded_nzb(resp) -> bytes:
        headers = getattr(resp, "headers", None) or {}
        content_length = headers.get("Content-Length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except (TypeError, ValueError) as err:
                raise NntpError("NZB server returned invalid Content-Length") from err
            if declared < 0:
                raise NntpError("NZB server returned invalid Content-Length")
            if declared > MAX_NZB_BYTES:
                raise NntpError("NZB download exceeds the 32 MiB safety limit")
        iter_fn = getattr(resp, "iter_content", None)
        if callable(iter_fn):
            chunks: list[bytes] = []
            total = 0
            for chunk in iter_fn(chunk_size=64 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_NZB_BYTES:
                    raise NntpError("NZB download exceeds the 32 MiB safety limit")
                chunks.append(chunk)
            if chunks:
                return b"".join(chunks)
        raw = bytes(getattr(resp, "content", b"") or b"")
        if len(raw) > MAX_NZB_BYTES:
            raise NntpError("NZB download exceeds the 32 MiB safety limit")
        return raw

    def reachable(self) -> bool:
        """Verify TCP/TLS reachability and authentication against the configured NNTP server."""
        if not self.configured:
            self.detail = "NNTP Host and Save Path are required"
            return False
        conn = self._new_conn()
        try:
            conn.connect()
            self.detail = f"Connected to {self._config.base_url}"
            return True
        except Exception as err:  # noqa: BLE001
            self.detail = str(err)
            return False
        finally:
            conn.close()

    def _fetch_nzb_bytes(self, source: str) -> bytes:
        text = str(source or "").strip()
        if text.lstrip().startswith("<"):
            return text.encode("utf-8")
        scheme = urlsplit(text).scheme.lower()
        if scheme not in ("http", "https"):
            raise NntpError(f"unsupported NZB source scheme: {scheme or 'none'}")
        # Imported here: downloaders imports this module.
        from .downloaders import _newznab_refusal, _refusal_for, retry_after_seconds
        current = text
        for _ in range(6):
            if not self._is_allowed_nzb_url(current):
                raise NntpError("NZB download URL is outside configured indexer origins")
            resp = None
            try:
                resp = self._session.get(
                    current,
                    timeout=self._config.timeout,
                    stream=True,
                    allow_redirects=False,
                )
            except requests.RequestException as err:
                raise NntpError(f"could not fetch NZB: {err.__class__.__name__}") from err

            try:
                status = int(getattr(resp, "status_code", 200) or 200)
                if status in (301, 302, 303, 307, 308):
                    location = str((getattr(resp, "headers", None) or {}).get("Location") or "").strip()
                    if not location:
                        raise NntpError("NZB redirect missing Location")
                    current = urljoin(current, location)
                    continue
                if hasattr(resp, "raise_for_status"):
                    try:
                        resp.raise_for_status()
                    except requests.HTTPError as err:
                        answer = getattr(err, "response", None)
                        refusal = _refusal_for(resp if answer is None else answer)
                        if refusal is not None:
                            raise self._refused(refusal) from None
                        raise
                data = self._read_bounded_nzb(resp)
                if b"<nzb" not in data[:4096].lower():
                    refusal = _newznab_refusal(data, retry_after_seconds(resp))
                    if refusal is not None:
                        raise self._refused(refusal)
                return data
            except requests.RequestException as err:
                raise NntpError(f"could not fetch NZB: {err.__class__.__name__}") from err
            finally:
                _close_response(resp)
        raise NntpError("too many redirects while fetching NZB")

    def add_nzb(self, data: bytes, *, name: str = "") -> bool:
        """Queue an NZB document ROMarr already fetched and validated."""
        if not data:
            self.last_error = "empty NZB"
            return False
        return self.add(data.decode("utf-8", errors="replace"), name=name)

    def add(self, url: str, *, save_path: str | None = None, name: str = "") -> bool:
        """Fetch and validate an NZB (inline XML or allowed indexer URL) and enqueue download."""
        del save_path
        self._added.refusal = None
        self._added.fetched = False
        self._ledger.unrecorded = ""
        if not self.configured:
            self.last_error = "Standalone Usenet client is not configured"
            return False
        try:
            xml_bytes = self._fetch_nzb_bytes(url)
            nzb_files = parse_nzb(xml_bytes)
        except NntpError as err:
            self.last_error = str(err)
            return False
        self._added.fetched = not str(url or "").lstrip().startswith("<")

        token = secrets.token_hex(8)
        job_id = f"nzb-{token}"
        safe_title = _safe_name(name or token, fallback=f"nzb-{token}")
        job_dir = Path(self._save_path) / f"{safe_title}-{token[:6]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = sum(seg.size for nf in nzb_files for seg in nf.segments)

        if not self._ledger.record(job_id, {
            "name": name or safe_title,
            "status": "queued",
            "job_dir": str(job_dir),
            "content_path": "",
            "save_path": str(job_dir),
            "size": total_bytes,
            "downloaded": 0,
            "error": "",
            "release_fault": False,
            "created_at": time.time(),
        }):
            # Nothing would ever report or import a job that is in no list.
            self.last_error = self._ledger.unrecorded
            with suppress(OSError):
                job_dir.rmdir()
            return False
        self.last_job_id = job_id
        self.last_error = ""
        ctrl = register_job_control(self._ledger.path, job_id)
        fut = self._pool.submit(self._run_job, job_id, job_dir, nzb_files, ctrl)
        set_job_future(ctrl, fut)
        return True

    @staticmethod
    def _verify_assembled_ranges(
        ranges: list[tuple[int, int]],
        expected_file_size: int | None,
        expected_parts: int | None,
        seen_parts: set[int],
    ) -> None:
        if not ranges:
            raise ArticleMissingError("NZB file produced no decoded segments")
        cursor = 1
        for begin, end in sorted(ranges):
            if begin > cursor:
                raise ArticleMissingError(
                    f"yEnc segment gap before byte {begin} (expected {cursor})"
                )
            if begin < cursor:
                raise ArticleMissingError(
                    f"yEnc segment overlap at byte {begin} (cursor {cursor})"
                )
            cursor = end + 1
        assembled = cursor - 1
        if expected_file_size and assembled != expected_file_size:
            raise ArticleMissingError(
                f"yEnc assembled size {assembled} does not match declared file size {expected_file_size}"
            )
        if expected_parts and seen_parts and len(seen_parts) != expected_parts:
            raise ArticleMissingError(
                f"yEnc part count mismatch: got {len(seen_parts)}, expected {expected_parts}"
            )

    def _run_job(
        self,
        job_id: str,
        job_dir: Path,
        nzb_files: list[NzbFile],
        ctrl,
    ) -> None:
        cancel_ev = ctrl.cancel
        with self._conn_cond:
            self._active_jobs += 1
        if cancel_ev.is_set() or self._ledger.get(job_id) is None:
            with self._conn_cond:
                self._active_jobs = max(0, self._active_jobs - 1)
            self._drain_idle_conns()
            clear_job_control(self._ledger.path, job_id, ctrl)
            return

        self._ledger.update(job_id, {"status": "downloading"})
        bytes_lock = threading.Lock()
        downloaded = 0

        def _fetch_segment(seg: NzbSegment) -> YencPart:
            if cancel_ev.is_set():
                raise NntpError("cancelled by user")
            last_exc: Exception | None = None
            for attempt in range(2):
                conn: NntpConnection | None = None
                reusable = False
                try:
                    conn = self._borrow_conn(cancel_ev)
                    lines = conn.fetch_body(seg.message_id)
                    part = decode_yenc(lines)
                    reusable = True
                    return part
                except (ArticleMissingError, NntpAuthError) as err:
                    # Connection stayed protocol-clean on 430; drop auth-failed connections.
                    reusable = isinstance(err, ArticleMissingError)
                    raise
                except (OSError, NntpError) as err:
                    last_exc = err
                    reusable = False
                    if attempt == 0 and not cancel_ev.is_set():
                        continue
                    raise
                finally:
                    self._release_conn(conn, reusable=reusable)
            raise NntpError(str(last_exc or "NNTP segment failed"))

        part_files: list[Path] = []
        # Reserve explicit subject filenames up front so an earlier obfuscated
        # entry recovering a yEnc name can never collide with a later subject
        # entry, and apply collision-safe placement to every finalized file.
        explicit_subject_names = {
            nf.filename.lower()
            for nf in nzb_files
            if _HAS_KNOWN_EXT_RE.search(nf.filename)
        }
        placed_names: set[str] = set()
        try:
            max_socks = min(
                self._connections,
                max(1, max(len(nf.segments) for nf in nzb_files)),
            )
            window = max(2, max_socks * 2)
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_socks, thread_name_prefix="romarr-nntp",
            ) as seg_pool:
                for nf in nzb_files:
                    if cancel_ev.is_set():
                        raise NntpError("cancelled by user")
                    part_path = job_dir / f".{nf.filename}.partial"
                    part_files.append(part_path)
                    is_par2 = nf.filename.lower().endswith(".par2")
                    ranges: list[tuple[int, int]] = []
                    seen_parts: set[int] = set()
                    expected_file_size: int | None = None
                    expected_parts: int | None = None
                    yenc_name = ""
                    try:
                        with open(part_path, "wb") as out:
                            seg_iter = iter(nf.segments)
                            pending: set[concurrent.futures.Future] = set()
                            for _ in range(window):
                                seg = next(seg_iter, None)
                                if seg is None:
                                    break
                                pending.add(seg_pool.submit(_fetch_segment, seg))
                            while pending:
                                if cancel_ev.is_set():
                                    for rem in pending:
                                        rem.cancel()
                                    raise NntpError("cancelled by user")
                                done, pending = concurrent.futures.wait(
                                    pending, timeout=0.2,
                                    return_when=concurrent.futures.FIRST_COMPLETED,
                                )
                                for fut in done:
                                    part = fut.result()
                                    if not yenc_name and part.name:
                                        yenc_name = part.name
                                    out.seek(max(0, part.begin - 1))
                                    out.write(part.data)
                                    ranges.append((part.begin, part.end))
                                    if part.part > 0:
                                        seen_parts.add(part.part)
                                    if part.total > 0 and expected_parts is None:
                                        expected_parts = part.total
                                    if part.file_size > 0:
                                        if expected_file_size is None:
                                            expected_file_size = part.file_size
                                        elif part.file_size != expected_file_size:
                                            raise ArticleMissingError(
                                                "inconsistent yEnc file sizes across parts"
                                            )
                                    with bytes_lock:
                                        downloaded += len(part.data)
                                    del part, fut
                                while len(pending) < window and not cancel_ev.is_set():
                                    seg = next(seg_iter, None)
                                    if seg is None:
                                        break
                                    pending.add(seg_pool.submit(_fetch_segment, seg))
                        self._verify_assembled_ranges(
                            ranges, expected_file_size, expected_parts, seen_parts,
                        )
                        chosen_name = nf.filename
                        reserved = placed_names
                        if yenc_name and not _HAS_KNOWN_EXT_RE.search(nf.filename):
                            safe_yenc = _safe_name(
                                os.path.basename(yenc_name.replace("\\", "/")),
                                fallback="",
                            )
                            if safe_yenc and _HAS_KNOWN_EXT_RE.search(safe_yenc):
                                chosen_name = safe_yenc
                                reserved = placed_names | explicit_subject_names
                        final_path = _unique_path(job_dir, chosen_name, reserved=reserved)
                        placed_names.add(final_path.name.lower())
                        os.replace(part_path, final_path)
                        part_files.remove(part_path)
                    except ArticleMissingError:
                        part_path.unlink(missing_ok=True)
                        if is_par2:
                            continue
                        raise
                    self._ledger.update(job_id, {"downloaded": downloaded})

            if cancel_ev.is_set():
                raise NntpError("cancelled by user")
            defer_unpack = bool(
                callable(self.malware_scan_enabled_provider)
                and self.malware_scan_enabled_provider()
            )
            if defer_unpack:
                # Preserve original archive volumes untouched until ROMarr's
                # fail-closed malware gate scans them in `import_completed()`.
                _prepare_usenet_filenames(job_dir)
                _check_usenet_bundle_gaps(job_dir)
            else:
                _unpack_usenet_archives(job_dir, cancel_ev=cancel_ev)
            self._ledger.update(job_id, {
                "status": "complete",
                "content_path": str(job_dir),
                "save_path": str(job_dir),
                "downloaded": downloaded,
                "needs_unpack": defer_unpack,
            })
        except ArticleMissingError as err:
            if not cancel_ev.is_set():
                self._ledger.update(job_id, {
                    "status": "error",
                    "error": str(err),
                    "release_fault": True,
                })
        except Exception as err:  # noqa: BLE001
            if not cancel_ev.is_set():
                self._ledger.update(job_id, {
                    "status": "error",
                    "error": str(err),
                    "release_fault": False,
                })
        finally:
            for pf in part_files:
                pf.unlink(missing_ok=True)
            with self._conn_cond:
                self._active_jobs = max(0, self._active_jobs - 1)
            self._drain_idle_conns()
            clear_job_control(self._ledger.path, job_id, ctrl)

    def unpack_after_scan(self, job_id: str, job_dir: Path) -> int:
        """Unpack deferred Usenet archives only after ROMarr's malware gate cleared them."""
        row = self._ledger.get(job_id)
        if row is not None and not row.get("needs_unpack"):
            return 0
        unpacked = _unpack_usenet_archives(Path(job_dir))
        if row is not None:
            self._ledger.update(job_id, {"needs_unpack": False})
        return unpacked

    def completed(self, timeout: float | None = None) -> list[dict]:
        """Return completed NZB job directories ready for ROMarr import."""
        del timeout
        if not self.configured:
            return []
        return [
            {
                "id": row["id"],
                "name": row.get("name", ""),
                "content_path": row.get("content_path", ""),
                "save_path": row.get("save_path", ""),
                "state": "complete",
                "size": int(row.get("size") or 0),
                "needs_unpack": bool(row.get("needs_unpack", False)),
            }
            for row in self._ledger.rows()
            if row.get("status") == "complete" and row.get("content_path")
        ]

    def active_downloads(self) -> list[dict]:
        """Return queued or downloading NZB jobs from the persistent ledger."""
        return [
            {
                "id": row["id"],
                "name": row.get("name", ""),
                "state": row.get("status", "downloading"),
                "worker_active": row.get("status") in ("queued", "downloading"),
                "size": int(row.get("size") or 0),
                "downloaded": int(row.get("downloaded") or 0),
            }
            for row in self._ledger.rows()
            if row.get("status") in ("queued", "downloading")
        ]

    def progress(self, *, deadline: float | None = None) -> dict[str, dict]:
        """Per-job progress from the NNTP ledger for the queue and dashboard monitor."""
        from .downloaders import _without_url_secrets

        out: dict[str, dict] = {}
        state_map = {"queued": "queuedDL", "downloading": "downloading", "error": "error", "failed": "error"}
        for row in self._ledger.rows():
            status = str(row.get("status") or "")
            dl_state = state_map.get(status)
            if not dl_state:
                continue
            size = int(row.get("size") or 0)
            done = int(row.get("downloaded") or 0)
            pct = round(max(0.0, min(100.0, (done / size) * 100.0)), 1) if size > 0 else 0.0
            raw_err = str(row.get("error") or row.get("detail") or "") if dl_state == "error" else ""
            out[str(row["id"])] = {
                "name": str(row.get("name") or "")[:240],
                "progress": pct,
                "eta": None,
                "speed": 0,
                "size": size if size > 0 else None,
                "downloaded": done if size > 0 else None,
                "dl_state": dl_state,
                "dl_detail": _without_url_secrets(raw_err)[:300] if raw_err else "",
            }
        return out

    def failed_jobs(self) -> list[dict]:
        """Return failed NZB jobs, preserving `release_fault` for 430/CRC failures."""
        return [
            {
                "id": row["id"],
                "name": row.get("name", ""),
                "detail": str(row.get("error") or "NNTP download failed"),
                "release_fault": bool(row.get("release_fault", False)),
            }
            for row in self._ledger.rows()
            if row.get("status") == "error"
        ]

    def remove_download(self, download_id: str, *, delete_files: bool = False) -> bool:
        """Cancel any active worker, wait for stop, remove ledger row, and optionally delete files."""
        raw_id = str(download_id or "").strip()
        if not raw_id:
            return False
        stopped = stop_job(self._ledger.path, raw_id, timeout=10.0)
        if not stopped:
            return False
        row = self._ledger.remove(raw_id)
        if row is None:
            return False
        if delete_files and stopped:
            job_dir = str(row.get("job_dir") or "")
            base = Path(self._save_path).resolve()
            if job_dir:
                p = Path(job_dir).resolve()
                if p.is_relative_to(base) and p != base:
                    shutil.rmtree(p, ignore_errors=True)
        return True
