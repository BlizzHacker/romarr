"""Construct client-side frontend artifacts; never open or edit client files."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import PurePosixPath, PureWindowsPath
import re
import unicodedata
import zipfile

from .frontends import mapped_rows
from .libretro import metadata as core_catalog
from .platforms import by_slug
from .presets import resolve_system

FORMATS = {
    "retroarch": "RetroArch playlist (.lpl)",
    "pegasus": "Pegasus metadata",
    "steam-deck": "Steam Deck desktop shortcuts (.zip)",
}
MAX_ROWS = 25_000
STEAM_MAX_ROWS = 2_000
_FLATPAK = ("/usr/bin/flatpak", "run", "org.libretro.RetroArch")
_NATIVE = ("/usr/bin/retroarch",)


@dataclass(frozen=True)
class Export:
    filename: str
    content_type: str
    data: bytes
    count: int
    excluded: int


def _line(value, limit=2048) -> str:
    text = str(value or "")
    return " ".join("".join(" " if unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"}
                            else char for char in text).split())[:limit]


def _name(value: str, fallback: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9 _.-]", "_", value).strip(" .")[:72].strip(" .")
    return safe or fallback


def _client_path(value: str):
    """Interpret mounted paths, never a URL/option or a request to read them."""
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096 or value.strip() != value
            or any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in value)):
        raise ValueError("Paths must be absolute single-line client filesystem paths.")
    p = PureWindowsPath(value)
    if not p.drive:
        p = PurePosixPath(value)
    if not p.is_absolute() or ".." in p.parts:
        raise ValueError("Paths must be absolute and cannot access a parent directory.")
    # A POSIX filename may be legal with backslashes, but it means something
    # different when an exporter crosses operating systems. Fail closed.
    if isinstance(p, PurePosixPath) and ("\\" in value or p.anchor != "/"):
        raise ValueError("POSIX paths cannot contain ambiguous separators.")
    if isinstance(p, PureWindowsPath) and (
            p.drive.startswith(("\\\\?", "\\\\."))
            or any(any(c in part for c in ':*?"<>|') or part.rstrip(" .") != part
                   or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",
                                   part.split(".", 1)[0].rstrip())
                   for part in p.parts[1:])):
        raise ValueError("Windows paths cannot name a device, stream, or wildcard.")
    return p


def _platform(slug: str):
    platform = by_slug(slug)
    if platform is None:
        raise ValueError("Choose a known ROMarr platform before exporting.")
    return platform


def core_profile(slug: str) -> dict:
    """Use the Emulator Hub's platform profile validated against Libretro data."""
    try:
        profile = resolve_system(slug)
    except ValueError:
        return {}
    requested = profile.get("libretro_core")
    return next((row for row in core_catalog()["items"] if row["id"] == requested), {})


def _core(slug: str, supplied: str):
    if not supplied:
        return None, "DETECT"
    path = _client_path(supplied)
    core = core_profile(slug)
    if not core:
        raise ValueError("Emulator Hub has no cataloged Libretro core for this platform.")
    if path.suffix.lower() not in {".so", ".dll", ".dylib"} or path.stem != core["id"]:
        raise ValueError(f"Choose the platform's Emulator Hub core: {core['id']} (.so, .dll or .dylib).")
    if isinstance(path, PureWindowsPath) != (path.suffix.lower() == ".dll"):
        raise ValueError("The core suffix does not match this client path.")
    return path, core["name"]


def _inputs(rows: list[dict], source: str, target: str, mode: str) -> tuple[list, int]:
    clean = []
    discarded = 0
    for row in rows:
        try:
            _client_path(row.get("path", ""))
        except ValueError:
            discarded += 1
            continue
        clean.append(row)
    if source or target:
        source, target = str(_client_path(source)), str(_client_path(target))
        selected = mapped_rows(clean, source, target)
        discarded += len(clean) - len(selected)
        clean = selected
    unique = {}
    for row in sorted(clean, key=lambda r: (
            str(r["path"]), str(r.get("dat_title") or ""), str(r.get("title") or ""))):
        try:
            path = _client_path(row["path"])
        except ValueError:
            discarded += 1
            continue
        text = path.as_posix()
        if mode == "steam-deck" and (not isinstance(path, PurePosixPath) or "%" in text):
            discarded += 1
            continue
        # The Pegasus placeholder is inserted by the frontend. Avoid
        # ambiguous Qt command quoting and metadata tokens in raw paths.
        if mode == "pegasus" and any(char in text for char in '"{}'):
            discarded += 1
            continue
        if path in unique:
            discarded += 1
            continue
        unique[path] = {**row, "client_path": path,
                        "label": (_line(row.get("dat_title"), 240)
                                  or _line(row.get("title"), 240) or _line(path.stem, 240))}
    return sorted(unique.values(), key=lambda x: (x["label"].casefold(),
                                                   x["client_path"].as_posix())), discarded


def _lpl(rows: list, slug: str, core_path, core_name: str) -> tuple[str, bytes]:
    system = _platform(slug)
    filename = f"ROMarr - {_name(system.name, slug)}.lpl"
    items = []
    for row in rows:
        crc = str(row.get("dat_crc") or "")
        items.append({
            "path": str(row["client_path"]), "label": row["label"],
            "core_path": "DETECT", "core_name": "DETECT",
            "crc32": (crc.upper() if re.fullmatch(r"[a-fA-F0-9]{8}", crc) else "00000000") + "|crc",
            "db_name": filename,
        })
    payload = {"version": "1.5", "default_core_path": str(core_path or "DETECT"),
               "default_core_name": core_name, "label_display_mode": 0,
               "right_thumbnail_mode": 0, "left_thumbnail_mode": 0, "sort_mode": 0,
               "items": items}
    return filename, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode()


def _pegasus(rows: list, slug: str, core_path) -> bytes:
    label = _line(_platform(slug).name, 120)
    lines = [f"collection: {label}", f"shortname: romarr-{slug}"]
    if core_path:
        text = core_path.as_posix()
        if any(c in text for c in '"{}%'):
            raise ValueError("Pegasus core paths cannot contain quoting or placeholder characters.")
        executable = "retroarch.exe" if isinstance(core_path, PureWindowsPath) else "retroarch"
        lines.append(f'launch: {executable} -L "{text}" "{{file.path}}"')
    for row in rows:
        lines.extend(("", f"game: {row['label']}", f"file: {row['client_path'].as_posix()}"))
        for key in ("developer", "genre"):
            value = _line(row.get(key), 512)
            if value:
                lines.append(f"{key}: {value}")
        date = str(row.get("releasedate") or "")
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}", date):
            lines.append(f"release: {date[:4]}-{date[4:6]}-{date[6:8]}")
        description = _line(row.get("desc"), 2048)
        if description:
            lines.append(f"description: {description}")
    return ("\n".join(lines) + "\n").encode()


def _desktop_arg(value: str) -> str:
    if "%" in value:
        raise ValueError("Desktop launch arguments cannot contain Steam field-code characters.")
    if re.fullmatch(r"[a-zA-Z0-9/_\-.]+", value):
        return value
    # First escape application argument grammar; then escape the backslashes
    # for the Desktop Entry string grammar. No shell is ever generated.
    quoted = '"' + re.sub(r'(["`$\\])', r'\\\1', value) + '"'
    return quoted.replace("\\", "\\\\")


def _desktop_text(value: str) -> str:
    return _line(value, 240).replace("\\", "\\\\")


def _zip_file(archive, name: str, content: bytes):
    if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name) or name.startswith("/")
            or ".." in PurePosixPath(name).parts):
        raise ValueError("Unsafe artifact filename.")
    item = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    item.compress_type = zipfile.ZIP_DEFLATED
    item.create_system = 3  # fixed Unix file metadata on every host
    item.external_attr = 0o100644 << 16
    archive.writestr(item, content)


def _deck_zip(rows: list, slug: str, core_path, mode: str) -> bytes:
    if mode not in {"flatpak", "native"}:
        raise ValueError("Choose Flatpak or native RetroArch on Steam Deck.")
    if not isinstance(core_path, PurePosixPath) or core_path.suffix != ".so":
        raise ValueError("Steam Deck export requires the installed Linux core (.so) path.")
    args = _FLATPAK if mode == "flatpak" else _NATIVE
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle:
        _zip_file(bundle, "README.txt", (
            "ROMarr Steam Deck shortcuts (manual import)\n"
            "Extract applications/ on the Deck and place its .desktop entries in "
            "~/.local/share/applications/ so they appear in the Desktop Mode application menu.\n"
            "Use Steam > Games > Add a Non-Steam Game, then select the launchers.\n"
            "Make sure the selected RetroArch installation can read the game and core paths.\n"
            "ROMarr does not install these files, edit shortcuts.vdf, or install Steam artwork.\n"
            "Optional offline shortcut merge: see docs/PORTABLE-EXPORTS.md in the ROMarr repository.\n"
        ).encode())
        _zip_file(bundle, "romarr-steam-shortcuts.json", (json.dumps({
            "version": 1, "profile": mode, "core": core_path.as_posix(),
            "entries": [{"name": row["label"], "rom": row["client_path"].as_posix()} for row in rows],
        }, ensure_ascii=False) + "\n").encode())
        for row in rows:
            path = row["client_path"].as_posix()
            label = _desktop_text(row["label"])
            identity = hashlib.sha256((slug + "\\0" + path).encode()).hexdigest()[:24]
            filename = f"applications/romarr-{slug}-{identity}.desktop"
            command = " ".join(_desktop_arg(token) for token in (*args, "-L", str(core_path), path))
            _zip_file(bundle, filename, (
                "[Desktop Entry]\nType=Application\n"
                f"Name={label}\nExec={command}\n"
                "Icon=applications-games\nTerminal=false\nCategories=Game;\n"
            ).encode())
    return output.getvalue()


def render(rows: list[dict], format_name: str, slug: str, *,
           source: str = "", target: str = "", core_path: str = "", steam: str = "flatpak") -> Export:
    if format_name not in FORMATS:
        raise ValueError("Choose RetroArch, Pegasus, or Steam Deck.")
    slug = _platform(slug).slug
    path, core_name = _core(slug, core_path)
    selected, excluded = _inputs(rows, source, target, format_name)
    if not selected:
        raise ValueError("No eligible local folder ROMs matched this platform and path mapping.")
    maximum = STEAM_MAX_ROWS if format_name == "steam-deck" else MAX_ROWS
    if len(selected) > maximum:
        raise ValueError(f"Export up to {maximum:,} games at once; narrow the server folder mapping.")
    if format_name == "retroarch":
        filename, data = _lpl(selected, slug, path, core_name)
        return Export(filename, "application/json; charset=utf-8", data, len(selected), excluded)
    if format_name == "pegasus":
        return Export("metadata.pegasus.txt", "text/plain; charset=utf-8",
                      _pegasus(selected, slug, path), len(selected), excluded)
    return Export(f"romarr-steam-deck-{slug}.zip", "application/zip",
                  _deck_zip(selected, slug, path, steam), len(selected), excluded)
