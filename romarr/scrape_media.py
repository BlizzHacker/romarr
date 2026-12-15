"""Box art and metadata on disk for a folder library (#542).

A RomM or Jellyfin library scrapes its own art. A plain folder that an
EmulationStation frontend reads (ES-DE, RetroBat, Batocera) does not: the
frontend looks for media files beside the ROMs and for a `gamelist.xml`,
and until something puts them there every game is a grey tile.

ROMarr already identifies games through the configured metadata providers
(ScreenScraper by hash, IGDB, RAWG, SteamGridDB covers). This module puts
what they found where the frontend looks:

* **ES-DE** reads media by file name from `downloaded_media/<system>/covers/`
  (and `screenshots/`, `marquees/`), and metadata from
  `gamelists/<system>/gamelist.xml`.
* **EmulationStation, RetroBat and Batocera** read `<system>/gamelist.xml`
  beside the ROMs, which points at images with relative paths, by convention
  `./images/<rom>-thumb.png`.

Three rules hold everywhere here, because a frontend's media folder is
somewhere people curate by hand:

1. **Never overwrite.** A file that exists for a game and a kind is the
   user's, whatever made it. Writes open with exclusive create.
2. **Never remove a gamelist field.** A merge only fills in what is empty;
   a description somebody typed survives every run.
3. **Preview first.** A preview reads only the disk and spends no provider
   quota; only an applied run asks providers anything.

ScreenScraper's free tier allows one request at a time and a daily quota,
so a run asks one game at a time with a pause between lookups, caps how many
games it asks about, and stops the moment the provider says the quota is
spent rather than burning the rest of the list on refusals.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

STYLES = {
    "es-de": "ES-DE (downloaded_media and gamelists folders)",
    "legacy": "EmulationStation / RetroBat / Batocera (images folder and gamelist.xml beside the ROMs)",
}
KINDS = ("cover", "screenshot", "marquee")

#: ES-DE's media folder for each kind.
_ESDE_FOLDERS = {"cover": "covers", "screenshot": "screenshots", "marquee": "marquees"}
#: The legacy file suffix for each kind (Skraper's convention, which RetroBat
#: and Batocera read) and the gamelist element that points at it.
_LEGACY_SUFFIX = {"cover": "thumb", "screenshot": "image", "marquee": "marquee"}
_LEGACY_TAG = {"cover": "thumbnail", "screenshot": "image", "marquee": "marquee"}

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_LIMIT = 200
DEFAULT_PAUSE = 1.2
TIMEOUT = 30
USER_AGENT = "ROMarr (+https://github.com/BlizzHacker/romarr)"

_UNSAFE_XML = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.I)


def style_for(cfg: dict) -> str:
    """The frontend layout a library scrapes for, or "" when it is off."""
    style = str((cfg or {}).get("scrape_media") or "").strip().lower()
    return style if style in STYLES else ""


def kinds_for(cfg: dict) -> tuple[str, ...]:
    """Covers always; screenshots and marquees when the library asks."""
    kinds = ["cover"]
    if (cfg or {}).get("scrape_screenshots"):
        kinds.append("screenshot")
    if (cfg or {}).get("scrape_marquees"):
        kinds.append("marquee")
    return tuple(kinds)


def media_root(cfg: dict, library_root: Path) -> Path:
    """ES-DE's downloaded_media folder for this library."""
    configured = str((cfg or {}).get("media_path") or "").strip()
    return Path(configured) if configured else Path(library_root) / "downloaded_media"


@dataclass(frozen=True)
class Target:
    """Where one kind of media for one game goes."""

    kind: str
    folder: Path
    base: str            # file name without extension
    tag: str = ""        # legacy gamelist element, "" for ES-DE

    def existing(self) -> Path | None:
        """The file already there for this game and kind, if any."""
        for ext in IMAGE_EXTENSIONS:
            candidate = self.folder / f"{self.base}{ext}"
            if candidate.is_file():
                return candidate
        return None


def system_of(rom_dir: Path) -> str:
    """The frontend's system name for a ROM folder: `snes` for both
    `<root>/snes/` and the nested layout's `<root>/snes/roms/`."""
    rom_dir = Path(rom_dir)
    return rom_dir.parent.name if rom_dir.name.lower() == "roms" else rom_dir.name


def game_key(rom_path: Path, folder: str | Path | None = None) -> tuple[Path, str, str]:
    """A game's system folder, media stem and gamelist path.

    A loose ROM is keyed on its own file: `snes/`, `Chrono Trigger`,
    `./Chrono Trigger.sfc`. A game that is a folder (a multi-disc set, an
    Xbox 360 GoD or XEX layout) is keyed on that folder, because its launch
    file -- `default.xex`, a hex package header -- names nothing and would
    make every such game share one picture: `xbox360/`, `Halo 3`,
    `./Halo 3/4D5307E6/00007000/0123...`.
    """
    rom_path = Path(rom_path)
    if not folder:
        return rom_path.parent, rom_path.stem, f"./{rom_path.name}"
    folder = Path(folder)
    try:
        inside = rom_path.relative_to(folder.parent).as_posix()
    except ValueError:
        inside = f"{folder.name}/{rom_path.name}"
    return folder.parent, folder.name, f"./{inside}"


def targets(style: str, rom_path: Path, kinds=KINDS, *, root: Path | None = None,
            folder: str | Path | None = None) -> list[Target]:
    """Where each wanted kind of media goes for one game (see `game_key`)."""
    system_dir, stem, _ = game_key(rom_path, folder)
    system = system_of(system_dir)
    out = []
    for kind in kinds:
        if style == "es-de":
            out.append(Target(kind, Path(root) / system / _ESDE_FOLDERS[kind], stem))
        elif style == "legacy":
            out.append(Target(kind, system_dir / "images",
                              f"{stem}-{_LEGACY_SUFFIX[kind]}", _LEGACY_TAG[kind]))
    return out


def gamelist_path(style: str, rom_dir: Path, *, root: Path | None = None) -> Path:
    """The gamelist.xml the frontend reads for one system folder."""
    rom_dir = Path(rom_dir)
    if style == "es-de":
        return Path(root).parent / "gamelists" / system_of(rom_dir) / "gamelist.xml"
    return rom_dir / "gamelist.xml"


# --- media downloads ----------------------------------------------------------

def sniff_image(head: bytes) -> str:
    """The image extension for these leading bytes, or "" for anything else."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return ""


def fetch_image(url: str) -> bytes:
    """An image's bytes, refusing anything but http(s) and anything too big."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("not an http(s) URL")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image is larger than 10 MB")
    return data


def save_image(target: Target, data: bytes) -> Path | None:
    """Write `data` for `target`, never replacing a file. None when refused."""
    ext = sniff_image(data[:16])
    if not ext or target.existing() is not None:
        return None
    target.folder.mkdir(parents=True, exist_ok=True)
    path = target.folder / f"{target.base}{ext}"
    try:
        with open(path, "xb") as handle:
            handle.write(data)
    except FileExistsError:
        return None
    return path


# --- gamelist.xml -------------------------------------------------------------

def es_date(released: str) -> str:
    """`1995-03-11`, `1995-03` or `1995` as EmulationStation's `19950311T000000`."""
    digits = re.findall(r"\d+", str(released or ""))
    if not digits or len(digits[0]) != 4:
        return ""
    year = digits[0]
    month = digits[1].zfill(2) if len(digits) > 1 else "01"
    day = digits[2].zfill(2) if len(digits) > 2 else "01"
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return ""
    return f"{year}{month}{day}T000000"


def gamelist_fields(identity: dict) -> dict:
    """The gamelist elements a provider's identity fills in."""
    identity = identity or {}
    genres = identity.get("genres") or []
    description = str(identity.get("summary") or "")
    source = identity.get("source")
    if source in ("MobyGames", "LaunchBox Games Database") and identity.get("source_url"):
        credit = "Data by MobyGames.com" if source == "MobyGames" else "LaunchBox Games Database"
        line = f"{credit}: {identity['source_url']}"
        description = f"{description}\n\n{line}" if description else line
    return {k: v for k, v in {
        "name": str(identity.get("title") or ""),
        "desc": description,
        "releasedate": es_date(str(identity.get("released") or "")),
        "developer": str(identity.get("developer") or ""),
        "genre": ", ".join(str(g) for g in genres if g),
    }.items() if v}


def _read_gamelist(path: Path) -> ET.Element:
    if not path.is_file():
        return ET.Element("gameList")
    return parse_gamelist(path.read_text(encoding="utf-8", errors="replace"))


def parse_gamelist(text: str) -> ET.Element:
    """Parse an EmulationStation gamelist without declarations or entities.

    Text with a NUL is refused too: a UTF-16 file read as UTF-8 keeps a NUL
    between every letter, which hides `<!DOCTYPE` from the check below, yet
    the XML parser still reads the file by its own encoding.
    """
    if "\x00" in text:
        raise ValueError("Gamelist is not UTF-8 text; refusing to parse it")
    if _UNSAFE_XML.search(text):
        raise ValueError("Gamelist declares a DOCTYPE or ENTITY; refusing to parse it")
    root = ET.fromstring(text)
    if root.tag != "gameList":
        raise ValueError("Not an EmulationStation gamelist")
    return root


def merge_gamelist(path: Path, entries: list[dict]) -> int:
    """Fill empty fields in `path` from `entries`; return the elements added.

    Each entry has `path` (`./rom.ext`) and any gamelist elements. A game the
    file does not list is added; a game it does list only gains elements that
    are missing or empty. Nothing is removed and nothing typed is replaced.
    The file is replaced atomically, so a frontend never reads half of it.
    """
    path = Path(path)
    root = _read_gamelist(path)
    games = {}
    for game in root.findall("game"):
        key = (game.findtext("path") or "").strip()
        if key:
            games.setdefault(key, game)
    added = 0
    for entry in entries:
        key = str(entry.get("path") or "").strip()
        if not key:
            continue
        game = games.get(key)
        if game is None:
            game = games[key] = ET.SubElement(root, "game")
            ET.SubElement(game, "path").text = key
        for tag, value in entry.items():
            if tag == "path" or not value:
                continue
            node = game.find(tag)
            if node is None:
                ET.SubElement(game, tag).text = str(value)
                added += 1
            elif not (node.text or "").strip():
                node.text = str(value)
                added += 1
    if not added:
        return 0
    ET.indent(root, space="  ")
    body = '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".gamelist-", suffix=".xml", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        # mkstemp makes the file owner-only (0600), and the rename would carry
        # that over, locking out a frontend running as another user.
        os.chmod(tmp, _gamelist_mode(path))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return added


def _process_umask() -> int:
    """This process's umask, read without changing it.

    `os.umask` can only be read by setting it, which is a race against every
    other thread creating a file. Linux publishes it in /proc instead.
    """
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    return 0o022


def _gamelist_mode(path: Path) -> int:
    """The mode a rewritten gamelist.xml should have.

    What a plain new file would get under this process's umask, or the old
    file's mode plus the read bits that umask grants: a frontend running as
    another user must be able to read it, and earlier ROMarr builds wrote
    owner-only (0600) gamelists that a rewrite should repair.
    """
    fresh = 0o666 & ~_process_umask()
    try:
        return (path.stat().st_mode & 0o777) | (fresh & 0o444)
    except OSError:
        return fresh


# --- planning and running -----------------------------------------------------

def plan(rows: list[dict], style: str, kinds=KINDS, *, root: Path | None = None,
         known=None) -> list[dict]:
    """What a run would fetch: each ROM missing at least one wanted kind.

    With `known(row)` (the identity ROMarr already holds for a game, or {}),
    also each game whose gamelist entry lacks a field that identity fills:
    a game identified after its art was saved (Sonic's release date) gets it
    from the next run, at no provider cost. A field nobody knows never makes
    a game reappear.

    Reads only the disk and stored identities, so a preview costs no
    provider quota.
    """
    out = []
    entries: dict[Path, dict] = {}

    def listed(gamelist: Path) -> dict:
        if gamelist not in entries:
            try:
                root_el = _read_gamelist(gamelist)
            except (OSError, ValueError, ET.ParseError):
                root_el = ET.Element("gameList")
            entries[gamelist] = {(g.findtext("path") or "").strip(): g
                                 for g in root_el.findall("game")}
        return entries[gamelist]

    for row in rows:
        rom = Path(str(row.get("path") or ""))
        if not rom.name:
            continue
        folder = str(row.get("folder") or "")
        system_dir, stem, entry_path = game_key(rom, folder)
        wanted = targets(style, rom, kinds, root=root, folder=folder)
        missing = [t.kind for t in wanted if t.existing() is None]
        if not missing and known is not None:
            fields = gamelist_fields(known(row) or {})
            game = listed(gamelist_path(style, system_dir, root=root)).get(entry_path)
            if fields and (game is None or any(
                    not (game.findtext(tag) or "").strip() for tag in fields)):
                missing = []
                out.append({"title": row.get("title") or stem, "file": rom.name,
                            "path": str(rom), "folder": folder,
                            "platform": row.get("platform") or "",
                            "system": system_of(system_dir), "missing": missing})
                continue
        if missing:
            out.append({"title": row.get("title") or stem, "file": rom.name,
                        "path": str(rom), "folder": folder,
                        "platform": row.get("platform") or "",
                        "system": system_of(system_dir), "missing": missing})
    return out


@dataclass
class Run:
    """One applied scrape and what it did, readable while it runs."""

    library: str = ""
    style: str = ""
    total: int = 0
    done: int = 0
    found: int = 0
    saved: int = 0
    not_found: int = 0
    failed: int = 0
    gamelist_fields: int = 0
    state: str = "running"      # running | done | quota | failed
    detail: str = ""
    started: float = field(default_factory=time.time)
    finished: float = 0.0

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "library", "style", "total", "done", "found", "saved", "not_found",
            "failed", "gamelist_fields", "state", "detail", "started", "finished")}


def _url_for(identity: dict, kind: str) -> str:
    return str(identity.get({"cover": "cover_url", "screenshot": "screenshot_url",
                             "marquee": "marquee_url"}[kind]) or "")


def _legacy_entry(entry_path: str, saved: dict[str, Path], have: dict[str, Path],
                  identity: dict) -> dict:
    entry = {"path": entry_path, **gamelist_fields(identity)}
    media = {**have, **saved}
    for kind, path in media.items():
        entry[_LEGACY_TAG[kind]] = f"./images/{path.name}"
    # A frontend shows <image> large; without a screenshot the cover is the
    # best picture there is, rather than none.
    if "image" not in entry and "cover" in media:
        entry["image"] = f"./images/{media['cover'].name}"
    return entry


def run(items: list[dict], identify, *, style: str, kinds=KINDS, root: Path | None = None,
        run_state: Run | None = None, fetch=None, quota_spent=lambda: False,
        pause: float = DEFAULT_PAUSE, sleep=time.sleep) -> Run:
    """Fetch and save media for planned `items`, then merge their gamelists.

    `identify(item)` returns a provider identity dict (title, summary,
    released, developer, genres, cover_url, screenshot_url, marquee_url) or
    {}; it is asked one item at a time with `pause` seconds between asks.
    """
    fetch = fetch or fetch_image
    state = run_state or Run(style=style)
    state.total = len(items)
    pending: dict[Path, list[dict]] = {}
    for index, item in enumerate(items):
        if index and pause:
            sleep(pause)
        rom = Path(item["path"])
        system_dir, _, entry_path = game_key(rom, item.get("folder"))
        try:
            identity = identify(item) or {}
        except Exception as exc:                   # noqa: BLE001 - one game, not the run
            identity = {}
            state.failed += 1
            state.detail = f"{rom.name}: {exc.__class__.__name__}"
        if quota_spent():
            state.state = "quota"
            state.detail = ("The metadata provider's daily quota is spent; "
                            "the rest waits for the next run.")
            break
        state.done += 1
        if not identity.get("title") and not identity.get("cover_url"):
            state.not_found += 1
            continue
        state.found += 1
        saved: dict[str, Path] = {}
        have: dict[str, Path] = {}
        for target in targets(style, rom, kinds, root=root, folder=item.get("folder")):
            existing = target.existing()
            if existing is not None:
                have[target.kind] = existing
                continue
            url = _url_for(identity, target.kind)
            if not url:
                continue
            try:
                if fetch is fetch_image and identity.get("source") in (
                        "LaunchBox Games Database", "MobyGames"):
                    from .catalog_metadata import fetch_cover
                    data = fetch_cover(identity["source"], url, MAX_IMAGE_BYTES)
                else:
                    data = fetch(url)
                path = save_image(target, data)
            except Exception as exc:               # noqa: BLE001 - a dead link is routine
                state.failed += 1
                state.detail = f"{rom.name}: {exc.__class__.__name__}"
                continue
            if path is not None:
                saved[target.kind] = path
                state.saved += 1
        # A just-imported folder supplies its artwork key but not its launch
        # file. Write the art now; the shelf scan supplies the canonical
        # launch path and its stored identity on the next library scrape.
        folder = item.get("folder")
        if folder and rom == Path(folder):
            continue
        if style == "legacy":
            entry = _legacy_entry(entry_path, saved, have, identity)
        else:
            entry = {"path": entry_path, **gamelist_fields(identity)}
        pending.setdefault(gamelist_path(style, system_dir, root=root), []).append(entry)
    for path, entries in pending.items():
        try:
            state.gamelist_fields += merge_gamelist(path, entries)
        except (OSError, ValueError, ET.ParseError) as exc:
            state.failed += 1
            state.detail = f"{path.name}: {exc}"
    if state.state == "running":
        state.state = "done"
    state.finished = time.time()
    return state
