"""Game-scoped manual references and confined reads of existing sibling PDFs."""

from __future__ import annotations

from contextlib import ExitStack
import ipaddress
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from urllib.parse import unquote, urlsplit

MAX_PDF_BYTES = 32 * 1024 * 1024
ARCHIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}")


def archive_url(identifier: str) -> str:
    """Construct a link to the browser reader, never a server fetch URL."""
    if not ARCHIVE_ID.fullmatch(identifier):
        raise ValueError("Invalid Archive.org manual identifier")
    return f"https://archive.org/details/{identifier}"


def pdf_url(value: str) -> str:
    """Accept an external HTTPS PDF link without resolving or fetching it."""
    if not isinstance(value, str):
        raise ValueError("Enter a public HTTPS link to a PDF")
    value = value.strip()
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        raise ValueError("Enter a public HTTPS link to a PDF") from None
    if (len(value) > 2048 or parts.scheme != "https" or "." not in host
            or parts.username is not None or parts.password is not None
            or port not in (None, 443) or "\\" in value
            or any(ord(c) < 33 or ord(c) == 127 for c in value)
            or host.endswith((".", ".localhost", ".local", ".internal"))
            or not unquote(parts.path).lower().endswith(".pdf")):
        raise ValueError("Enter a public HTTPS link to a PDF")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if re.fullmatch(r"[A-Za-z0-9.-]+", host) and not host.rsplit(".", 1)[-1].isdigit():
            return value
    raise ValueError("Enter a public HTTPS link to a PDF")


def archive_pdf_url(identifier: str, value: str) -> str:
    """Accept only a file URL inside the selected Archive.org item."""
    archive_url(identifier)
    direct = pdf_url(value)
    parts = urlsplit(direct)
    candidate = unquote(parts.path)
    prefix = f"/download/{identifier}/"
    if (parts.hostname != "archive.org" or not candidate.startswith(prefix)
            or not candidate[len(prefix):] or any(p in {"", ".", ".."} for p in candidate[len(prefix):].split("/"))
            or "\\" in candidate):
        raise ValueError("The PDF is not in the selected Archive.org item")
    return direct


def basename(value: str) -> str:
    """Accept one real basename, never a path (including Windows drive paths)."""
    if (not value or value in {".", ".."} or "/" in value or "\\" in value
            or PureWindowsPath(value).drive or any(ord(c) < 32 for c in value)):
        return ""
    return value


def sibling_names(rom: Path) -> tuple[str, ...]:
    """Bound discovery to stable variants of this ROM's own name."""
    stem = rom.stem
    return (stem + ".pdf", stem + ".PDF", stem + "-manual.pdf", stem + ".manual.pdf")


def _within(path: Path, root: Path) -> Path:
    """Resolve a candidate and reject escape through paths or symlinks."""
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or resolved == root:
        raise OSError("File is outside the configured library")
    return resolved


def rom_location(root: Path, path: Path) -> tuple[Path, Path] | None:
    """Locate a real, scoped ROM; do not trust a backend-supplied path."""
    try:
        root = root.resolve(strict=True)
        resolved = _within(path, root)
        if path.is_symlink() or not resolved.is_file():
            return None
        return root, resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _open_scoped(root: Path, path: Path, stack: ExitStack):
    """Open one file under the resolved root, without following raced symlinks."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    if nofollow and os.open in os.supports_dir_fd:
        parts = path.relative_to(root).parts
        dflags = os.O_RDONLY | os.O_DIRECTORY | nofollow
        directory = os.open(root, dflags)
        stack.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, dflags, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], flags | nofollow, dir_fd=directory)
        return stack.enter_context(os.fdopen(fd, "rb"))
    # Windows does not expose openat. Check the resolved path and file identity
    # after opening, before any bytes from the descriptor are used.
    if _within(path, root) != path or path.is_symlink():
        raise OSError("Manual path changed")
    fd = os.open(path, flags | nofollow)
    handle = stack.enter_context(os.fdopen(fd, "rb"))
    if _within(path, root) != path or not os.path.samestat(os.fstat(fd), path.lstat()):
        raise OSError("Manual path changed")
    return handle


def _sibling_pdf(
    location: tuple[Path, Path] | None, name: str, *, read=False,
) -> tuple[bytes, os.stat_result] | None:
    """Validate or read a bounded, regular PDF beside the exact selected ROM."""
    if location is None:
        return None
    root, rom = location
    if name not in sibling_names(rom):
        return None
    try:
        with ExitStack() as stack:
            handle = _open_scoped(root, rom.with_name(name), stack)
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not 5 < info.st_size <= MAX_PDF_BYTES:
                return None
            head = handle.read(5)
            if head != b"%PDF-":
                return None
            if not read:
                return b"", info
            body = handle.read(MAX_PDF_BYTES + 1 - len(head))
            return (head + body, info) if len(head) + len(body) <= MAX_PDF_BYTES else None
    except (OSError, RuntimeError, ValueError):
        return None


def sibling_pdf(location: tuple[Path, Path] | None, name: str, *, read=False) -> bytes | None:
    """Return the scoped PDF data, or an empty byte string when only checking."""
    result = _sibling_pdf(location, name, read=read)
    return result[0] if result is not None else None


def sibling_candidates(location: tuple[Path, Path] | None) -> list[str]:
    """List candidates once per validated filesystem object, in preference order."""
    if location is None:
        return []
    seen: set[tuple[int, int]] = set()
    names = []
    for name in sibling_names(location[1]):
        result = _sibling_pdf(location, name)
        if result is None:
            continue
        _, info = result
        identity = (info.st_dev, info.st_ino)
        # Some filesystems cannot provide an identity. Do not collapse files
        # merely because they share the unknown inode value.
        if info.st_ino:
            if identity in seen:
                continue
            seen.add(identity)
        names.append(name)
    return names
