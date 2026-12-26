"""Strict payload safety & executable guard for ROMarr downloads and ROM Hub plugins.

Every console, handheld, arcade, fantasy-console and retro-computer download
must contain actual ROM/disc/patch/manual files for its platform -- never an
unexpected Windows/macOS/Linux executable or script.

Executables (``.exe``, ``.msi``, etc.) are permitted when EITHER:
  1. the target platform is an explicit installer-capable PC platform
     (``win``, ``windows``, ``pc``, ``dos``) AND the source or release
     explicitly declares that installers/repacks are expected
     (``allows_installers=True``), OR
  2. the file is a native classic MS-DOS archive member (``.exe``, ``.com``,
     ``.bat`` inside an archive on ``dos``/``msdos``; ``MZ`` binary magic
     allowed only on ``.exe``/``.com`` members).

Disguised double extensions (e.g. ``Game.gba.exe``, ``Rom.zip.scr``) are
refused unconditionally on every platform, including PC repacks and DOS.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
from pathlib import Path
import shutil
import subprocess
import tarfile
import threading
import time
from typing import Any
from urllib.parse import unquote, urlsplit
import zipfile

log = logging.getLogger(__name__)

MALWARE_ADVISORY_URL = "https://kypwny.net/weblog/vimms-lair-setup-instaler-malware"

#: PC platforms that may legitimately hold executables ONLY when installers are expected.
INSTALLER_CAPABLE_PLATFORMS = frozenset({"win", "windows", "pc", "dos"})

#: Plugins that explicitly declare repack / PC installer payloads.
INSTALLER_PLUGINS = frozenset({"repacks", "exo2romm"})

#: Classic MS-DOS platforms whose legitimate game archives contain native DOS
#: executables (``.exe``, ``.com``) and batch launchers (``.bat``).
DOS_PLATFORMS = frozenset({"dos", "msdos", "ms-dos"})
DOS_NATIVE_ARCHIVE_EXTENSIONS = frozenset({".exe", ".com", ".bat"})
DOS_NATIVE_BINARY_EXTENSIONS = frozenset({".exe", ".com"})
_DOS_BAT_TEXT_BYTES = frozenset({0x09, 0x0A, 0x0C, 0x0D, 0x1A, 0x1B, *range(0x20, 0x7F)})

#: Native console ROM/package formats that share an extension with a host executable
#: format. Allowed ONLY on their matching console platforms (binary magic is still checked).
NATIVE_CONSOLE_FORMAT_EXEMPTIONS: dict[str, frozenset[str]] = {
    ".pkg": frozenset({"ps3", "ps4", "ps5", "psvita", "vita"}),
    ".vb": frozenset({"virtualboy", "vb"}),
}

#: Extensions capable of running arbitrary code or launching malware on a host OS.
BLOCKED_EXECUTABLE_EXTENSIONS = frozenset({
    ".exe", ".msi", ".msp", ".msix", ".appx", ".appxbundle",
    ".bat", ".cmd", ".com", ".scr", ".pif", ".vbs", ".vbe",
    ".js", ".jse", ".wsf", ".wsh", ".ps1", ".psm1", ".psd1",
    ".hta", ".lnk", ".dll", ".cpl", ".reg", ".inf", ".jar",
    ".docm", ".xlsm", ".pptm", ".scf", ".url", ".application",
    ".gadget", ".msh", ".msh1", ".msh2", ".mshxml", ".vb",
    ".command", ".pkg", ".dmg", ".sh",
})

#: Extensions that should never appear just before an executable suffix.
DISGUISED_MEDIA_EXTENSIONS = frozenset({
    ".7z", ".a26", ".a78", ".bin", ".bps", ".cbz", ".cbr", ".cci", ".cdi",
    ".chd", ".cia", ".cso", ".cue", ".dsk", ".gb", ".gba", ".gbc", ".gcm",
    ".gdi", ".gen", ".gg", ".img", ".ips", ".iso", ".lha", ".lnx", ".m3u",
    ".md", ".mds", ".n64", ".nds", ".nes", ".nro", ".nsp", ".nsz", ".p8",
    ".pbp", ".pce", ".pdf", ".rar", ".rom", ".rpx", ".rvz", ".sfc", ".smc",
    ".sms", ".tap", ".tic", ".tzx", ".ups", ".v64", ".vpk", ".wasm", ".wbfs",
    ".wua", ".wud", ".wux", ".xci", ".xcz", ".xdelta", ".z64", ".zip", ".3ds",
})

#: Archive container extensions that are inspected member-by-member.
ARCHIVE_EXTENSIONS = frozenset({".zip", ".7z", ".rar", ".tar", ".tgz", ".gz", ".bz2", ".xz"})

#: Shared non-executable helper/patch/manual extensions valid alongside ROMs.
COMMON_SAFE_CONTENT_EXTENSIONS = frozenset({
    ".zip", ".7z", ".rar", ".tar", ".tgz", ".gz", ".lha", ".lzh",
    ".ips", ".bps", ".ups", ".xdelta", ".vcdiff", ".ppf",
    ".pdf", ".cbz", ".cbr", ".txt", ".md", ".nfo", ".m3u", ".cue",
    ".png", ".jpg", ".jpeg", ".webp", ".sav", ".srm", ".cht",
})

#: Expected ROM / cartridge / disc / homebrew extensions per platform slug.
PLATFORM_EXPECTED_EXTENSIONS: dict[str, frozenset[str]] = {
    "nes": frozenset({".nes", ".fds", ".unf", ".unif", ".nsf"}),
    "famicom": frozenset({".nes", ".fds", ".unf", ".unif"}),
    "snes": frozenset({".sfc", ".smc", ".swc", ".fig", ".bs", ".st", ".spc"}),
    "sfam": frozenset({".sfc", ".smc", ".swc", ".fig", ".bs"}),
    "gb": frozenset({".gb", ".sgb"}),
    "gbc": frozenset({".gbc", ".gb"}),
    "gba": frozenset({".gba", ".srl"}),
    "n64": frozenset({".z64", ".n64", ".v64", ".ndd"}),
    "nds": frozenset({".nds", ".dsi", ".ids", ".srl"}),
    "3ds": frozenset({".3ds", ".cia", ".cci", ".cxi", ".3dsx"}),
    "ngc": frozenset({".iso", ".gcm", ".gcz", ".rvz", ".ciso", ".wbfs", ".nkit"}),
    "gc": frozenset({".iso", ".gcm", ".gcz", ".rvz", ".ciso", ".nkit"}),
    "wii": frozenset({".wbfs", ".iso", ".rvz", ".gcz", ".wad", ".dol", ".elf", ".nkit"}),
    "wiiu": frozenset({".wua", ".wux", ".wud", ".rpx", ".wuhb", ".app", ".h3"}),
    "switch": frozenset({".nsp", ".xci", ".nsz", ".xcz", ".nro", ".nca"}),
    "psx": frozenset({".chd", ".cue", ".bin", ".iso", ".pbp", ".img", ".ccd", ".mds", ".mdf"}),
    "ps2": frozenset({".iso", ".chd", ".cso", ".zso", ".bin", ".cue", ".gz"}),
    "ps3": frozenset({".iso", ".pkg", ".rap", ".bin", ".sfb"}),
    "psp": frozenset({".iso", ".cso", ".pbp", ".chd", ".prx"}),
    "psvita": frozenset({".vpk", ".pkg", ".zip"}),
    "vita": frozenset({".vpk", ".pkg", ".zip"}),
    "genesis": frozenset({".md", ".gen", ".smd", ".bin", ".68k", ".sgd"}),
    "genesis-slash-megadrive": frozenset({".md", ".gen", ".smd", ".bin", ".68k"}),
    "sms": frozenset({".sms", ".sg", ".bin"}),
    "gamegear": frozenset({".gg", ".bin"}),
    "saturn": frozenset({".chd", ".cue", ".bin", ".iso", ".mds", ".mdf"}),
    "dc": frozenset({".chd", ".gdi", ".cdi", ".cue", ".bin", ".iso"}),
    "segacd": frozenset({".chd", ".cue", ".bin", ".iso"}),
    "sega32": frozenset({".32x", ".bin", ".md"}),
    "tg16": frozenset({".pce", ".chd", ".cue", ".bin", ".sgx"}),
    "pce": frozenset({".pce", ".chd", ".cue", ".bin", ".sgx"}),
    "atari2600": frozenset({".a26", ".bin", ".rom"}),
    "atari5200": frozenset({".a52", ".bin", ".rom"}),
    "atari7800": frozenset({".a78", ".bin", ".rom"}),
    "lynx": frozenset({".lnx", ".o", ".lyx"}),
    "jaguar": frozenset({".j64", ".jag", ".rom", ".abs", ".cof"}),
    "neogeo": frozenset({".zip", ".7z", ".neo"}),
    "arcade": frozenset({".zip", ".7z", ".chd"}),
    "amiga": frozenset({".adf", ".adz", ".dms", ".hdf", ".lha", ".ipf", ".whdload", ".cue", ".iso"}),
    "c64": frozenset({".d64", ".t64", ".prg", ".crt", ".tap", ".g64", ".nib"}),
    "msx": frozenset({".rom", ".mx1", ".mx2", ".dsk", ".cas", ".ri"}),
    "msx2": frozenset({".rom", ".mx2", ".dsk", ".cas"}),
    "zx-spectrum": frozenset({".tap", ".tzx", ".z80", ".sna", ".szx", ".dsk", ".trd", ".scl"}),
    "pico8": frozenset({".p8", ".png"}),
    "pico-8": frozenset({".p8", ".png"}),
    "tic80": frozenset({".tic"}),
    "tic-80": frozenset({".tic"}),
    "wasm4": frozenset({".wasm"}),
    "wasm-4": frozenset({".wasm"}),
    "scummvm": frozenset({".scummvm", ".zip", ".7z", ".tar", ".gz"}),
    "virtualboy": frozenset({".vb", ".vboy", ".bin"}),
    "wonderswan": frozenset({".ws", ".wsc"}),
    "ngp": frozenset({".ngp", ".ngc"}),
    "colecovision": frozenset({".col", ".rom", ".bin"}),
    "intellivision": frozenset({".int", ".bin", ".rom"}),
    "dos": frozenset({".zip", ".7z", ".dosz", ".exe", ".com", ".bat", ".img", ".ima", ".iso", ".cue", ".bin", ".conf"}),
    "msdos": frozenset({".zip", ".7z", ".dosz", ".exe", ".com", ".bat", ".img", ".ima", ".iso", ".cue", ".bin", ".conf"}),
}

#: Binary headers identifying executable payloads regardless of filename extension.
_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"MZ", "Windows PE/DOS executable (MZ header)"),
    (b"\x7fELF", "Linux/Unix ELF executable"),
    (b"\xfe\xed\xfa\xce", "macOS Mach-O 32-bit executable"),
    (b"\xce\xfa\xed\xfe", "macOS Mach-O 32-bit executable"),
    (b"\xfe\xed\xfa\xcf", "macOS Mach-O 64-bit executable"),
    (b"\xcf\xfa\xed\xfe", "macOS Mach-O 64-bit executable"),
    (b"\xca\xfe\xba\xbe", "Mach-O universal/Java class binary"),
    (b"L\x00\x00\x00\x01\x14\x02\x00", "Windows shell shortcut (.lnk)"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "Windows MSI/OLE2 installer"),
    (b"#!", "shell/interpreter script"),
)

#: Platforms whose legitimate homebrew/ROM formats genuinely use ELF/WASM/etc.
_ELF_ALLOWED_PLATFORMS = frozenset({"wii", "wiiu", "ps2", "ps3", "psp", "psvita", "vita", "switch", "linux"})

_AUDIT_LOCK = threading.Lock()
_RECENT_BLOCKS: deque[dict[str, Any]] = deque(maxlen=50)
_TOTAL_BLOCKED = 0


def _record_block(source: str, platform: str, target: str, reason: str) -> None:
    global _TOTAL_BLOCKED
    with _AUDIT_LOCK:
        _TOTAL_BLOCKED += 1
        _RECENT_BLOCKS.appendleft({
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": str(source or "unknown")[:64],
            "platform": str(platform or "")[:40],
            "target": str(target or "")[:180],
            "reason": str(reason or "")[:300],
        })


def normalize_platform(platform: str | None) -> str:
    return str(platform or "").strip().lower()


def allows_installers_for(slug: str = "", platform: str = "", *,
                          explicit_allow: bool = False) -> bool:
    """True only when platform is PC/DOS AND the source explicitly expects installers."""
    plat = normalize_platform(platform)
    if plat not in INSTALLER_CAPABLE_PLATFORMS:
        return False
    return bool(explicit_allow or str(slug or "").strip().lower() in INSTALLER_PLUGINS)


def split_suffixes(filename: str) -> tuple[str, str]:
    """Return ``(previous_suffix, last_suffix)`` in lowercase from a filename."""
    clean = str(filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    if not clean or "." not in clean:
        return "", ""
    parts = clean.split(".")
    if len(parts) < 2:
        return "", ""
    last = "." + parts[-1].lower()
    prev = ("." + parts[-2].lower()) if len(parts) >= 3 else ""
    return prev, last


def check_filename(filename: str, platform: str = "", *,
                   allows_installers: bool = False,
                   inside_archive: bool = False,
                   source: str = "") -> str:
    """Return a refusal reason for ``filename``, or ``""`` when allowed."""
    clean = str(filename or "").strip()
    if not clean:
        return ""
    prev, last = split_suffixes(clean)
    if not last:
        return ""
    if last in BLOCKED_EXECUTABLE_EXTENSIONS and prev in DISGUISED_MEDIA_EXTENSIONS:
        reason = (
            f"Blocked disguised executable {clean!r} ({prev}{last}). "
            f"Never run fake ROM installers. Advisory: {MALWARE_ADVISORY_URL}"
        )
        _record_block(source, platform, clean, reason)
        return reason
    if last in BLOCKED_EXECUTABLE_EXTENSIONS:
        plat = normalize_platform(platform)
        if plat in NATIVE_CONSOLE_FORMAT_EXEMPTIONS.get(last, ()):
            return ""
        if inside_archive and plat in DOS_PLATFORMS and last in DOS_NATIVE_ARCHIVE_EXTENSIONS:
            return ""
        if allows_installers and plat in INSTALLER_CAPABLE_PLATFORMS:
            return ""
        # `.com` in a web hostname (not a file path) is handled by check_delivery_target.
        reason = (
            f"Blocked unexpected executable {clean!r} ({last}) for "
            f"{plat or 'ROM/console'} download — executables are only allowed for "
            f"explicit PC repacks/installers with malware scanning. "
            f"Advisory: {MALWARE_ADVISORY_URL}"
        )
        _record_block(source, platform, clean, reason)
        return reason
    return ""


def check_delivery_target(url: str, filename: str = "", platform: str = "", *,
                          allows_installers: bool = False,
                          source: str = "") -> str:
    """Validate a URL and optional filename before Direct, JDownloader, or Browser handoff."""
    if filename:
        reason = check_filename(filename, platform, allows_installers=allows_installers, source=source)
        if reason:
            return reason
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https", "magnet"):
        reason = f"Blocked unsupported URL scheme {parsed.scheme!r} for delivery"
        _record_block(source, platform, raw, reason)
        return reason
    path_name = unquote((parsed.path or "").rsplit("/", 1)[-1]).strip()
    if path_name:
        reason = check_filename(path_name, platform, allows_installers=allows_installers, source=source)
        if reason:
            return reason
    return ""


def _magic_refusal(header: bytes, name: str, platform: str, *,
                   allows_installers: bool,
                   inside_archive: bool = False) -> str:
    plat = normalize_platform(platform)
    if allows_installers and plat in INSTALLER_CAPABLE_PLATFORMS:
        return ""
    _, last_ext = split_suffixes(name)
    for sig, label in _MAGIC_SIGNATURES:
        if not header.startswith(sig):
            continue
        if sig == b"\x7fELF" and plat in _ELF_ALLOWED_PLATFORMS:
            continue
        if (
            sig == b"MZ"
            and inside_archive
            and plat in DOS_PLATFORMS
            and last_ext in DOS_NATIVE_BINARY_EXTENSIONS
        ):
            continue
        if sig == b"MZ":
            if inside_archive and plat in DOS_PLATFORMS and last_ext == ".bat":
                # Batch scripts are text (including DOS ANSI ESC 0x1B and EOF 0x1A);
                # reject any binary MZ payload (even short or stubless headers) while
                # still allowing text commands like `MZGAME.EXE`.
                if all(b in _DOS_BAT_TEXT_BYTES for b in header[:64]):
                    continue
            else:
                # Confirm PE/NE/LE/DOS executable rather than accidental 2-byte ROM header
                # by checking reasonable length & non-text or PE offset / DOS stub clues.
                if len(header) < 64:
                    continue
                pe_off = int.from_bytes(header[60:64], "little")
                is_dos_stub = b"DOS" in header[:64] or b"This program" in header or (0x40 <= pe_off <= 0x400)
                if not is_dos_stub and Path(name).suffix.lower() not in (".exe", ".dll", ".scr", ".com", ".bin", ".rom"):
                    continue
        if sig == b"\xca\xfe\xba\xbe" and Path(name).suffix.lower() not in (".jar", ".class", ".macho", ".bin", ""):
            continue
        return (
            f"Blocked disguised binary payload {name!r}: detected {label} "
            f"inside {plat or 'ROM/console'} download. Advisory: {MALWARE_ADVISORY_URL}"
        )
    return ""


def _resolve_bsdtar() -> str | None:
    """Resolve a verified libarchive bsdtar/tar executable (including Windows System32\\tar.exe)."""
    from .library import bsdtar_path

    return bsdtar_path()


def _list_archive_members(path: Path) -> tuple[list[str], str]:
    """List archive member paths safely without executing or extracting anything.

    Returns ``(members, error)``. Parse/read failures return a non-empty ``error``
    rather than an empty member list so corrupted archives fail closed.
    """
    suf = path.suffix.lower()
    name_low = path.name.lower()
    if suf == ".zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                return [m for m in zf.namelist() if not m.endswith("/")], ""
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
            return [], f"unreadable or corrupted ZIP archive {path.name!r}: {exc}"
    if suf in (".tar", ".tgz", ".tbz2", ".txz") or name_low.endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        try:
            with tarfile.open(path, "r:*") as tf:
                return [m.name for m in tf.getmembers() if m.isfile()], ""
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            return [], f"unreadable or corrupted TAR archive {path.name!r}: {exc}"
    if suf in (".7z", ".rar"):
        bsdtar = _resolve_bsdtar()
        if not bsdtar:
            return [], f"cannot inspect {suf.upper()} archive {path.name!r}: bsdtar is unavailable"
        try:
            abs_path = str(path.resolve())
            proc = subprocess.run(
                [bsdtar, "-tf", abs_path],
                capture_output=True, text=True, timeout=20, check=False,
            )
            if proc.returncode == 0:
                return [line.strip() for line in proc.stdout.splitlines()
                        if line.strip() and not line.endswith("/")], ""
            err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = err_tail[-1] if err_tail else f"exit code {proc.returncode}"
            return [], f"unreadable or corrupted {suf.upper()} archive {path.name!r}: {detail}"
        except (OSError, subprocess.SubprocessError) as exc:
            return [], f"failed to inspect {suf.upper()} archive {path.name!r}: {exc}"
    return [], ""


_BSDTAR_MAX_MEMBERS = 256
_BSDTAR_INSPECT_BUDGET_S = 20.0


def _inspect_bsdtar_member_magic(path: Path, members: list[str], platform: str, *,
                                 allows_installers: bool) -> tuple[str, str]:
    """Inspect magic bytes of every member inside 7z/RAR archives via bsdtar -xOf.

    Fails closed when bsdtar is unavailable, the archive exceeds the bounded
    member or wall-clock inspection budget, or any member extraction errors.
    """
    if not members:
        return "", ""
    bsdtar = _resolve_bsdtar()
    if not bsdtar:
        return (
            f"Blocked {path.suffix.upper()} archive {path.name!r}: bsdtar is unavailable to inspect archive members.",
            "<archive>",
        )
    if len(members) > _BSDTAR_MAX_MEMBERS:
        return (
            f"Blocked archive {path.name!r}: contains {len(members)} members, exceeding the "
            f"{_BSDTAR_MAX_MEMBERS}-member safety inspection limit.",
            "<archive>",
        )
    abs_path = str(path.resolve())
    deadline = time.monotonic() + _BSDTAR_INSPECT_BUDGET_S
    for member in members:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return (
                f"Blocked archive {path.name!r}: member magic inspection exceeded "
                f"{_BSDTAR_INSPECT_BUDGET_S:.0f}s time budget.",
                member,
            )
        try:
            proc = subprocess.Popen(
                [bsdtar, "-xOf", abs_path, "--", member],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"Blocked archive {path.name!r}: failed to inspect member {member!r}: {exc}", member

        read_box: list[bytes] = []
        err_box: list[BaseException] = []

        def _read_head() -> None:
            try:
                data = proc.stdout.read(512) if proc.stdout is not None else b""
                read_box.append(data)
            except BaseException as exc:  # pragma: no cover - defensive pipe read guard
                err_box.append(exc)

        reader = threading.Thread(target=_read_head, daemon=True)
        reader.start()
        reader.join(timeout=max(0.05, remaining))
        timed_out = reader.is_alive()
        try:
            if timed_out:
                proc.kill()
            else:
                proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        if timed_out:
            reader.join(timeout=1.0)
            return (
                f"Blocked archive {path.name!r}: member magic inspection timed out on {member!r}.",
                member,
            )
        if err_box:
            return (
                f"Blocked archive {path.name!r}: error reading member {member!r}: {err_box[0]}",
                member,
            )
        head = read_box[0] if read_box else b""
        if head:
            m_magic = _magic_refusal(
                head, member, platform,
                allows_installers=allows_installers,
                inside_archive=True,
            )
            if m_magic:
                return m_magic, member
    return "", ""


def inspect_downloaded_file(path: Path, platform: str = "", *,
                            allows_installers: bool = False,
                            source: str = "",
                            delete_on_block: bool = True) -> None:
    """Strictly validate a downloaded file's name, magic bytes, and archive members.

    Deletes the file (when ``delete_on_block`` is True) and raises ``RuntimeError``
    if an unexpected executable, script, or disguised binary is detected.
    """
    target = Path(path)
    reason = check_filename(target.name, platform, allows_installers=allows_installers, source=source)
    if reason:
        if delete_on_block:
            target.unlink(missing_ok=True)
        raise RuntimeError(reason)

    if not target.is_file():
        return

    try:
        with target.open("rb") as fh:
            header = fh.read(256)
    except OSError:
        header = b""

    magic_reason = _magic_refusal(header, target.name, platform, allows_installers=allows_installers)
    if magic_reason:
        _record_block(source, platform, target.name, magic_reason)
        if delete_on_block:
            target.unlink(missing_ok=True)
        raise RuntimeError(magic_reason)

    members, archive_err = _list_archive_members(target)
    if archive_err:
        reason = f"Blocked {archive_err}"
        _record_block(source, platform, f"{target.name}!<corrupt>", reason)
        if delete_on_block:
            target.unlink(missing_ok=True)
        raise RuntimeError(reason)
    if members:
        blocked_members: list[str] = []
        for member in members:
            m_reason = check_filename(
                member, platform,
                allows_installers=allows_installers,
                inside_archive=True,
                source=source,
            )
            if m_reason:
                blocked_members.append(member)
        if blocked_members:
            reason = (
                f"Blocked archive {target.name!r} containing unexpected executable(s) "
                f"{blocked_members[:3]!r}. Executables are only allowed for explicit PC "
                f"repacks/installers. Advisory: {MALWARE_ADVISORY_URL}"
            )
            if delete_on_block:
                target.unlink(missing_ok=True)
            raise RuntimeError(reason)

    # Inspect magic bytes of archive members (ZIP, TAR/TAR.*, and 7z/RAR via bsdtar)
    # and fail closed on corrupted archives.
    name_low = target.name.lower()
    is_zip = target.suffix.lower() == ".zip"
    is_tar = (
        target.suffix.lower() in (".tar", ".tgz", ".tbz2", ".txz")
        or name_low.endswith((".tar.gz", ".tar.bz2", ".tar.xz"))
    )
    if is_zip:
        zip_magic_err = ""
        zip_magic_member = ""
        try:
            with zipfile.ZipFile(target, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    with zf.open(info, "r") as mf:
                        m_head = mf.read(512)
                        if m_head:
                            m_magic = _magic_refusal(
                                m_head, info.filename, platform,
                                allows_installers=allows_installers,
                                inside_archive=True,
                            )
                            if m_magic:
                                zip_magic_err = m_magic
                                zip_magic_member = info.filename
                                break
                        # Drain member to EOF so zipfile validates CRC-32 across the entire stream.
                        while mf.read(65536):
                            pass
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
            zip_magic_err = f"Blocked unreadable or corrupted ZIP archive {target.name!r}: {exc}"
            zip_magic_member = "<corrupt>"
        if zip_magic_err:
            _record_block(source, platform, f"{target.name}!{zip_magic_member}", zip_magic_err)
            if delete_on_block:
                target.unlink(missing_ok=True)
            raise RuntimeError(zip_magic_err)
    elif is_tar:
        tar_magic_err = ""
        tar_magic_member = ""
        try:
            with tarfile.open(target, "r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile() or member.size <= 0:
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    try:
                        m_head = extracted.read(512)
                    finally:
                        extracted.close()
                    m_magic = _magic_refusal(
                        m_head, member.name, platform,
                        allows_installers=allows_installers,
                        inside_archive=True,
                    )
                    if m_magic:
                        tar_magic_err = m_magic
                        tar_magic_member = member.name
                        break
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            tar_magic_err = f"Blocked unreadable or corrupted TAR archive {target.name!r}: {exc}"
            tar_magic_member = "<corrupt>"
        if tar_magic_err:
            _record_block(source, platform, f"{target.name}!{tar_magic_member}", tar_magic_err)
            if delete_on_block:
                target.unlink(missing_ok=True)
            raise RuntimeError(tar_magic_err)
    elif target.suffix.lower() in (".7z", ".rar") and members:
        bsdtar_err, bsdtar_member = _inspect_bsdtar_member_magic(
            target, members, platform, allows_installers=allows_installers,
        )
        if bsdtar_err:
            _record_block(source, platform, f"{target.name}!{bsdtar_member}", bsdtar_err)
            if delete_on_block:
                target.unlink(missing_ok=True)
            raise RuntimeError(bsdtar_err)


def plugin_safety_profile(slug: str, capabilities: list[str] | tuple[str, ...],
                          platforms: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    """Return a user-facing safety shield summary for one ROM Hub plugin."""
    caps = set(capabilities or ())
    slug_low = str(slug or "").strip().lower()
    allows_inst = slug_low in INSTALLER_PLUGINS
    can_download = bool(caps & {"importer", "torrent", "stream"})
    if not can_download:
        mode = "metadata_only"
        label = "Read-Only / Metadata"
        summary = "Does not download game binaries directly."
    elif allows_inst:
        mode = "installer_verified"
        label = "Installer + Malware Gate"
        summary = (
            "PC repack/installer source: disguised double extensions are blocked and "
            "unpacked installers require an enabled malware scanner (ClamAV)."
        )
    else:
        mode = "rom_only"
        label = "Strict ROM-Only Guard"
        summary = (
            "Blocks all unexpected executables (.exe, .msi, scripts, disguised MZ/ELF/Mach-O "
            "binaries) both directly and inside .zip/.7z/.rar/.tar archives."
        )
    expected: set[str] = set()
    for plat in platforms or ():
        expected.update(PLATFORM_EXPECTED_EXTENSIONS.get(normalize_platform(plat), ()))
    return {
        "mode": mode,
        "label": label,
        "summary": summary,
        "allows_installers": allows_inst,
        "guard_active": True,
        "blocked_extensions_count": len(BLOCKED_EXECUTABLE_EXTENSIONS),
        "expected_extensions": sorted(expected)[:24],
        "advisory_url": MALWARE_ADVISORY_URL,
    }


def safety_status() -> dict[str, Any]:
    """Live overview for ``GET /api/v1/hub/safety``."""
    with _AUDIT_LOCK:
        blocks = list(_RECENT_BLOCKS)
        total = _TOTAL_BLOCKED
    return {
        "guard_active": True,
        "strict_rom_only_default": True,
        "executables_only_for_repacks": True,
        "installer_plugins": sorted(INSTALLER_PLUGINS),
        "blocked_extensions_count": len(BLOCKED_EXECUTABLE_EXTENSIONS),
        "blocked_extensions": sorted(BLOCKED_EXECUTABLE_EXTENSIONS),
        "covered_platforms_count": len(PLATFORM_EXPECTED_EXTENSIONS),
        "magic_byte_inspection": True,
        "archive_inspection": sorted(ARCHIVE_EXTENSIONS),
        "total_blocked": total,
        "recent_blocks": blocks,
        "advisory_url": MALWARE_ADVISORY_URL,
    }
