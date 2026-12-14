"""Unified companion media connectors: Books, Comics, Game Manuals, and Music/Soundtracks.

Connects ROMarr to self-hosted companion servers configured in Settings -> Libraries:
  * Komga (books, comics, tabletop RPGs, game manuals)
  * Jellyfin (books/comics libraries AND music/soundtrack libraries)
  * Plex (music/soundtrack & audiobook libraries)
  * ROMarr's own game manual attachments & local sibling PDFs

All upstream calls target strictly configured library origins; item IDs are
validated against a strict token pattern before constructing upstream paths.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import requests

from .libraries import SECRET_PLACEHOLDER, jellyfin_auth_headers

log = logging.getLogger(__name__)

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_MAX_COVER_BYTES = 8 * 1024 * 1024
_MAX_STREAM_BYTES = 32 * 1024 * 1024


def _clean_secret(value: Any) -> str:
    s = str(value or "").strip()
    return "" if s == SECRET_PLACEHOLDER else s


def _configured_servers(service, kinds: tuple[str, ...]) -> list[dict]:
    out: list[dict] = []
    for cfg in (service.store.list_items("libraries") or []):
        if not isinstance(cfg, dict) or not cfg.get("enable", True):
            continue
        kind = str(cfg.get("type") or "").strip().lower()
        url = str(cfg.get("url") or "").strip().rstrip("/")
        if kind in kinds and url.startswith(("http://", "https://")):
            out.append(cfg)
    return out


def _find_server(service, source: str, server_id: str = "") -> dict | None:
    kind_map = {
        "komga": ("komga",),
        "plex": ("plex",),
        "jellyfin": ("jellyemu", "jellyfin"),
    }
    kinds = kind_map.get(source.lower(), ())
    if not kinds:
        return None
    servers = _configured_servers(service, kinds)
    if server_id:
        for s in servers:
            if str(s.get("id") or "") == server_id:
                return s
    return servers[0] if servers else None


def _komga_auth(cfg: dict) -> tuple[dict[str, str], tuple[str, str] | None]:
    headers: dict[str, str] = {"Accept": "application/json"}
    api_key = _clean_secret(cfg.get("api_key"))
    if api_key:
        headers["X-API-Key"] = api_key
        return headers, None
    user = str(cfg.get("username") or "").strip()
    pw = _clean_secret(cfg.get("password"))
    if user and pw:
        return headers, (user, pw)
    return headers, None


def _plex_headers(cfg: dict) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    token = _clean_secret(cfg.get("api_key"))
    if token:
        headers["X-Plex-Token"] = token
    return headers


def _jf_headers(cfg: dict) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    token = _clean_secret(cfg.get("api_key"))
    if token:
        try:
            headers.update(jellyfin_auth_headers(token))
        except ValueError:
            pass
    return headers


def _manual_roots(service) -> list[Path]:
    """Deduplicated existing library root directories that may hold local game manual PDFs."""
    roots: list[Path] = []
    seen: set[str] = set()
    candidates: list[str] = []
    lib_path = str(service.store.settings.get("library_path") or "").strip()
    if lib_path:
        candidates.append(lib_path)
    for cfg in (service.store.list_items("libraries") or []):
        if isinstance(cfg, dict):
            p = str(cfg.get("path") or "").strip()
            if p:
                candidates.append(p)
    for raw in candidates:
        try:
            resolved = Path(raw).resolve()
        except OSError:
            continue
        key = str(resolved)
        if key not in seen and resolved.is_dir():
            seen.add(key)
            roots.append(resolved)
    return roots


def serve_local_manual(service, root_idx: str, rel_path: str) -> tuple[int, str, bytes, str]:
    """Serve one discovered local PDF manual strictly inside a configured library root."""
    try:
        idx = int(str(root_idx or "0"))
    except ValueError:
        return 400, "text/plain", b"Invalid manual root", ""
    roots = _manual_roots(service)
    if idx < 0 or idx >= len(roots):
        return 404, "text/plain", b"Manual root not found", ""
    clean_rel = str(rel_path or "").replace("\\", "/").lstrip("/")
    if not clean_rel or ".." in clean_rel.split("/") or "\x00" in clean_rel:
        return 400, "text/plain", b"Invalid manual path", ""
    root = roots[idx]
    try:
        target = (root / clean_rel).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return 403, "text/plain", b"Forbidden", ""
    if not target.is_file() or target.suffix.lower() != ".pdf":
        return 404, "text/plain", b"Manual not found", ""
    try:
        size = target.stat().st_size
        if size > _MAX_STREAM_BYTES:
            return 413, "text/plain", b"Manual too large", ""
        return 200, "application/pdf", target.read_bytes(), target.name
    except OSError:
        return 500, "text/plain", b"Unable to read manual", ""


def _collect_game_manuals(service, q: str = "", limit: int = 60) -> list[dict]:
    """Gather saved ROMarr game manual links and local sibling PDF manuals."""
    manuals: list[dict] = []
    q_low = q.strip().lower()
    seen: set[str] = set()

    # 1. Saved manual attachments in ROMarr store (if present)
    try:
        saved = service.store.settings.get("game_manuals") or {}
        if isinstance(saved, dict):
            for game_key, entry in saved.items():
                if not isinstance(entry, dict):
                    continue
                title = str(entry.get("title") or entry.get("name") or game_key)
                if q_low and q_low not in title.lower():
                    continue
                url = str(entry.get("url") or entry.get("pdf_url") or entry.get("archive_url") or "")
                uid = f"saved:{game_key}"
                if uid in seen:
                    continue
                seen.add(uid)
                manuals.append({
                    "id": str(game_key),
                    "title": title,
                    "source": "manual",
                    "source_label": "Game Manual",
                    "library": str(entry.get("platform") or "Game Manuals"),
                    "kind": "pdf",
                    "url": url,
                    "subtitle": str(entry.get("filename") or "Attached game manual"),
                })
    except Exception:
        pass

    # 2. Local PDF manuals discovered under configured library paths (fair per-platform scan)
    roots = _manual_roots(service)
    for root_idx, root in enumerate(roots):
        if len(manuals) >= limit:
            break
        try:
            top_entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        # Scan each top-level platform folder with its own entry budget so large ROM folders
        # (like a*/c* arcade sets) cannot starve dos/, win/, or manuals/ folders.
        for top in top_entries:
            if len(manuals) >= limit:
                break
            if top.is_file() and top.name.lower().endswith(".pdf"):
                stem = Path(top.name).stem
                if q_low and q_low not in stem.lower():
                    continue
                uid = f"pdf:{root_idx}:{top.name}"
                if uid not in seen:
                    seen.add(uid)
                    manuals.append({
                        "id": uid,
                        "title": stem,
                        "source": "manual",
                        "source_label": "Game Manual PDF",
                        "library": "Manuals",
                        "kind": "pdf",
                        "url": f"/api/v1/media/manual?root={root_idx}&path={quote(top.name)}",
                        "subtitle": top.name,
                    })
                continue
            if not top.is_dir():
                continue
            per_plat_checked = 0
            try:
                for dirpath, dirnames, filenames in os.walk(top.path):
                    depth = len(Path(dirpath).relative_to(root).parts)
                    if depth > 3:
                        dirnames[:] = []
                        continue
                    for fn in filenames:
                        per_plat_checked += 1
                        if per_plat_checked > 2500 or len(manuals) >= limit:
                            break
                        if not fn.lower().endswith(".pdf"):
                            continue
                        rel_dir = Path(dirpath).relative_to(root)
                        rel_posix = (rel_dir / fn).as_posix()
                        game_folder = rel_dir.parts[1] if len(rel_dir.parts) >= 2 else ""
                        stem = Path(fn).stem
                        title = f"{game_folder} — {stem}" if game_folder and stem.lower() in ("manual", "refcard", "readme", "quick reference card") else stem
                        if q_low and q_low not in title.lower() and q_low not in rel_posix.lower():
                            continue
                        uid = f"pdf:{root_idx}:{rel_posix}"
                        if uid in seen:
                            continue
                        seen.add(uid)
                        manuals.append({
                            "id": uid,
                            "title": title,
                            "source": "manual",
                            "source_label": "Game Manual PDF",
                            "library": rel_dir.parts[0] if rel_dir.parts else "Manuals",
                            "kind": "pdf",
                            "url": f"/api/v1/media/manual?root={root_idx}&path={quote(rel_posix)}",
                            "subtitle": fn,
                        })
                    if per_plat_checked > 2500 or len(manuals) >= limit:
                        break
            except OSError:
                continue
    return manuals[:limit]


def list_books_comics_manuals(service, *, q: str = "", source: str = "",
                              library_id: str = "", limit: int = 48,
                              offset: int = 0) -> dict:
    """Aggregate books, comics, tabletop RPGs, and game manuals across Komga, Jellyfin, and ROMarr."""
    limit = max(1, min(int(limit or 48), 100))
    offset = max(0, int(offset or 0))
    source_filter = source.strip().lower()
    q_clean = q.strip()

    sources: list[dict] = []
    libraries: list[dict] = []
    items: list[dict] = []

    # --- Komga ---
    for cfg in _configured_servers(service, ("komga",)):
        base = str(cfg["url"]).rstrip("/")
        srv_id = str(cfg.get("id") or "")
        srv_name = str(cfg.get("name") or "Komga")
        pub = str(cfg.get("public_url") or base).rstrip("/")
        headers, auth = _komga_auth(cfg)
        src_entry = {
            "id": srv_id,
            "source": "komga",
            "name": srv_name,
            "url": base,
            "public_url": pub,
            "connected": False,
            "auth_required": not bool(headers.get("X-API-Key") or auth),
            "error": "",
        }
        try:
            r_libs = requests.get(f"{base}/api/v1/libraries", headers=headers, auth=auth, timeout=6)
            if r_libs.status_code == 200:
                src_entry["connected"] = True
                klibs = r_libs.json() if isinstance(r_libs.json(), list) else []
                lib_names: dict[str, str] = {}
                for kl in klibs:
                    kid = str(kl.get("id") or "")
                    kname = str(kl.get("name") or "Library")
                    lib_names[kid] = kname
                    libraries.append({
                        "id": kid,
                        "name": kname,
                        "source": "komga",
                        "server_id": srv_id,
                        "server_name": srv_name,
                    })
                if not source_filter or source_filter == "komga":
                    page = offset // limit
                    params: dict[str, Any] = {"page": page, "size": limit, "sort": "metadata.titleSort,asc"}
                    if q_clean:
                        params["search"] = q_clean
                    if library_id and _SAFE_ID.fullmatch(library_id):
                        params["library_id"] = library_id
                    r_ser = requests.get(
                        f"{base}/api/v1/series", params=params, headers=headers, auth=auth, timeout=8
                    )
                    if r_ser.status_code == 200:
                        payload = r_ser.json() or {}
                        for s in (payload.get("content") or []):
                            sid = str(s.get("id") or "")
                            if not _SAFE_ID.fullmatch(sid):
                                continue
                            meta = s.get("metadata") or {}
                            title = str(meta.get("title") or s.get("name") or sid)
                            lid = str(s.get("libraryId") or "")
                            bcount = int(s.get("booksCount") or 0)
                            items.append({
                                "id": sid,
                                "title": title,
                                "source": "komga",
                                "source_label": srv_name,
                                "server_id": srv_id,
                                "library": lib_names.get(lid, "Komga"),
                                "library_id": lid,
                                "kind": "series",
                                "count": bcount,
                                "subtitle": f"{bcount} {'book' if bcount == 1 else 'books'}"
                                            + (f" · {meta.get('publisher')}" if meta.get("publisher") else ""),
                                "cover_url": f"/api/v1/media/cover?source=komga&id={quote(sid)}&server_id={quote(srv_id)}",
                                "shell_url": base,
                                "shell_path": f"/series/{sid}",
                                "open_url": f"{pub}/series/{sid}",
                            })
            elif r_libs.status_code in (401, 403):
                src_entry["auth_required"] = True
                src_entry["error"] = "Add a Komga API key in Settings -> Libraries to list books & comics inline."
            else:
                src_entry["error"] = f"Komga returned HTTP {r_libs.status_code}"
        except requests.RequestException as err:
            src_entry["error"] = f"Unreachable ({type(err).__name__})"
        sources.append(src_entry)

    # --- Jellyfin Books/Comics/TableTop ---
    for cfg in _configured_servers(service, ("jellyemu", "jellyfin")):
        base = str(cfg["url"]).rstrip("/")
        srv_id = str(cfg.get("id") or "")
        srv_name = str(cfg.get("name") or "Jellyfin")
        pub = str(cfg.get("public_url") or base).rstrip("/")
        headers = _jf_headers(cfg)
        if not (headers.get("X-Emby-Token") or headers.get("Authorization")):
            continue
        try:
            r_vf = requests.get(f"{base}/Library/VirtualFolders", headers=headers, timeout=6)
            if r_vf.status_code != 200:
                continue
            book_libs = [
                vf for vf in (r_vf.json() or [])
                if str(vf.get("CollectionType") or "").lower() == "books" and vf.get("ItemId")
            ]
            if not book_libs:
                continue
            sources.append({
                "id": srv_id,
                "source": "jellyfin",
                "name": f"{srv_name} (Books & Comics)",
                "url": base,
                "public_url": pub,
                "connected": True,
                "auth_required": False,
                "error": "",
            })
            for bl in book_libs:
                libraries.append({
                    "id": str(bl["ItemId"]),
                    "name": str(bl.get("Name") or "Books"),
                    "source": "jellyfin",
                    "server_id": srv_id,
                    "server_name": srv_name,
                })
            if not source_filter or source_filter == "jellyfin":
                target_libs = [
                    bl for bl in book_libs
                    if not library_id or str(bl["ItemId"]) == library_id
                ]
                per_lib = max(6, limit // max(1, len(target_libs)))
                for bl in target_libs:
                    params = {
                        "ParentId": str(bl["ItemId"]),
                        "Recursive": "true",
                        "IncludeItemTypes": "Book",
                        "Limit": str(per_lib),
                        "StartIndex": str(offset),
                        "SortBy": "SortName",
                        "SortOrder": "Ascending",
                    }
                    if q_clean:
                        params["SearchTerm"] = q_clean
                    r_it = requests.get(f"{base}/Items", params=params, headers=headers, timeout=8)
                    if r_it.status_code != 200:
                        continue
                    for it in (r_it.json().get("Items") or []):
                        iid = str(it.get("Id") or "")
                        if not _SAFE_ID.fullmatch(iid):
                            continue
                        items.append({
                            "id": iid,
                            "title": str(it.get("Name") or iid),
                            "source": "jellyfin",
                            "source_label": f"{srv_name} Books",
                            "server_id": srv_id,
                            "library": str(bl.get("Name") or "Books"),
                            "library_id": str(bl["ItemId"]),
                            "kind": "book",
                            "subtitle": str(it.get("SeriesName") or bl.get("Name") or "Book"),
                            "cover_url": f"/api/v1/media/cover?source=jellyfin&id={quote(iid)}&server_id={quote(srv_id)}",
                            "shell_url": base,
                            "shell_path": f"/web/index.html#!/details?id={iid}",
                            "open_url": f"{pub}/web/index.html#!/details?id={iid}",
                        })
        except requests.RequestException:
            continue

    # --- ROMarr Game Manuals ---
    manuals = _collect_game_manuals(service, q=q_clean, limit=limit) if (not source_filter or source_filter == "manual") else []
    sources.append({
        "id": "romarr-manuals",
        "source": "manual",
        "name": "Game Manuals",
        "url": "",
        "public_url": "",
        "connected": True,
        "auth_required": False,
        "error": "",
    })

    return {
        "sources": sources,
        "libraries": libraries,
        "items": items[:limit],
        "manuals": manuals,
        "total": len(items) + len(manuals),
    }


def list_music_soundtracks(service, *, q: str = "", source: str = "",
                           library_id: str = "", limit: int = 48,
                           offset: int = 0) -> dict:
    """Aggregate music albums & playable tracks across Plex and Jellyfin."""
    limit = max(1, min(int(limit or 48), 100))
    offset = max(0, int(offset or 0))
    source_filter = source.strip().lower()
    q_clean = q.strip()

    sources: list[dict] = []
    libraries: list[dict] = []
    albums: list[dict] = []
    tracks: list[dict] = []

    # --- Plex Music ---
    for cfg in _configured_servers(service, ("plex",)):
        base = str(cfg["url"]).rstrip("/")
        srv_id = str(cfg.get("id") or "")
        srv_name = str(cfg.get("name") or "Plex")
        pub = str(cfg.get("public_url") or base).rstrip("/")
        headers = _plex_headers(cfg)
        src_entry = {
            "id": srv_id,
            "source": "plex",
            "name": srv_name,
            "url": base,
            "public_url": pub,
            "connected": False,
            "auth_required": not bool(headers.get("X-Plex-Token")),
            "error": "",
        }
        try:
            r_sec = requests.get(f"{base}/library/sections", headers=headers, timeout=6)
            if r_sec.status_code == 200:
                src_entry["connected"] = True
                dirs = (r_sec.json().get("MediaContainer") or {}).get("Directory") or []
                music_secs = sorted(
                    [d for d in dirs if str(d.get("type") or "").lower() == "artist"],
                    key=lambda d: (0 if "music" in str(d.get("title") or "").lower() else 1, str(d.get("title") or "")),
                )
                for sec in music_secs:
                    skey = str(sec.get("key") or "")
                    stitle = str(sec.get("title") or "Music")
                    libraries.append({
                        "id": skey,
                        "name": stitle,
                        "source": "plex",
                        "server_id": srv_id,
                        "server_name": srv_name,
                    })
                if not source_filter or source_filter == "plex":
                    wanted_secs = [
                        d for d in music_secs
                        if not library_id or str(d.get("key") or "") == library_id
                    ]
                    if not wanted_secs and cfg.get("library_id"):
                        wanted_secs = [{"key": str(cfg["library_id"]), "title": "Music"}]
                    for sec in wanted_secs[:2]:
                        skey = str(sec.get("key") or "")
                        if not _SAFE_ID.fullmatch(skey):
                            continue
                        # Albums (type=9)
                        a_params: dict[str, Any] = {
                            "type": "9",
                            "X-Plex-Container-Start": str(offset),
                            "X-Plex-Container-Size": str(min(limit, 30)),
                        }
                        if q_clean:
                            a_params["title"] = q_clean
                        r_alb = requests.get(
                            f"{base}/library/sections/{skey}/all", params=a_params, headers=headers, timeout=8
                        )
                        if r_alb.status_code == 200:
                            for m in ((r_alb.json().get("MediaContainer") or {}).get("Metadata") or []):
                                rkey = str(m.get("ratingKey") or "")
                                if not _SAFE_ID.fullmatch(rkey):
                                    continue
                                albums.append({
                                    "id": rkey,
                                    "title": str(m.get("title") or rkey),
                                    "artist": str(m.get("parentTitle") or ""),
                                    "year": m.get("year"),
                                    "source": "plex",
                                    "source_label": srv_name,
                                    "server_id": srv_id,
                                    "library": str(sec.get("title") or "Music"),
                                    "library_id": skey,
                                    "cover_url": f"/api/v1/media/cover?source=plex&id={quote(rkey)}&server_id={quote(srv_id)}",
                                    "shell_url": base,
                                    "open_url": f"{pub}/web/index.html",
                                })
                        # Tracks (type=10)
                        t_params: dict[str, Any] = {
                            "type": "10",
                            "X-Plex-Container-Start": str(offset),
                            "X-Plex-Container-Size": str(min(limit, 30)),
                        }
                        if q_clean:
                            t_params["title"] = q_clean
                        r_tr = requests.get(
                            f"{base}/library/sections/{skey}/all", params=t_params, headers=headers, timeout=8
                        )
                        if r_tr.status_code == 200:
                            for m in ((r_tr.json().get("MediaContainer") or {}).get("Metadata") or []):
                                rkey = str(m.get("ratingKey") or "")
                                if not _SAFE_ID.fullmatch(rkey):
                                    continue
                                tracks.append({
                                    "id": rkey,
                                    "title": str(m.get("title") or rkey),
                                    "artist": str(m.get("grandparentTitle") or m.get("originalTitle") or ""),
                                    "album": str(m.get("parentTitle") or ""),
                                    "duration_ms": int(m.get("duration") or 0),
                                    "source": "plex",
                                    "source_label": srv_name,
                                    "server_id": srv_id,
                                    "library": str(sec.get("title") or "Music"),
                                    "cover_url": f"/api/v1/media/cover?source=plex&id={quote(rkey)}&server_id={quote(srv_id)}",
                                    "stream_url": f"/api/v1/media/stream?source=plex&id={quote(rkey)}&server_id={quote(srv_id)}",
                                })
            elif r_sec.status_code in (401, 403):
                src_entry["auth_required"] = True
                src_entry["error"] = "Add your X-Plex-Token in Settings -> Libraries to browse & stream Plex music."
            else:
                src_entry["error"] = f"Plex returned HTTP {r_sec.status_code}"
        except requests.RequestException as err:
            src_entry["error"] = f"Unreachable ({type(err).__name__})"
        sources.append(src_entry)

    # --- Jellyfin Music ---
    for cfg in _configured_servers(service, ("jellyemu", "jellyfin")):
        base = str(cfg["url"]).rstrip("/")
        srv_id = str(cfg.get("id") or "")
        srv_name = str(cfg.get("name") or "Jellyfin")
        pub = str(cfg.get("public_url") or base).rstrip("/")
        headers = _jf_headers(cfg)
        if not (headers.get("X-Emby-Token") or headers.get("Authorization")):
            continue
        try:
            r_vf = requests.get(f"{base}/Library/VirtualFolders", headers=headers, timeout=6)
            if r_vf.status_code != 200:
                continue
            music_libs = [
                vf for vf in (r_vf.json() or [])
                if str(vf.get("CollectionType") or "").lower() == "music" and vf.get("ItemId")
            ]
            if not music_libs:
                continue
            sources.append({
                "id": srv_id,
                "source": "jellyfin",
                "name": f"{srv_name} (Music)",
                "url": base,
                "public_url": pub,
                "connected": True,
                "auth_required": False,
                "error": "",
            })
            for ml in music_libs:
                libraries.append({
                    "id": str(ml["ItemId"]),
                    "name": str(ml.get("Name") or "Music"),
                    "source": "jellyfin",
                    "server_id": srv_id,
                    "server_name": srv_name,
                })
            if not source_filter or source_filter == "jellyfin":
                for ml in music_libs:
                    if library_id and str(ml["ItemId"]) != library_id:
                        continue
                    # Albums
                    a_params = {
                        "ParentId": str(ml["ItemId"]),
                        "Recursive": "true",
                        "IncludeItemTypes": "MusicAlbum",
                        "Limit": str(min(limit, 30)),
                        "StartIndex": str(offset),
                        "SortBy": "SortName",
                    }
                    if q_clean:
                        a_params["SearchTerm"] = q_clean
                    r_alb = requests.get(f"{base}/Items", params=a_params, headers=headers, timeout=8)
                    if r_alb.status_code == 200:
                        for it in (r_alb.json().get("Items") or []):
                            iid = str(it.get("Id") or "")
                            if not _SAFE_ID.fullmatch(iid):
                                continue
                            albums.append({
                                "id": iid,
                                "title": str(it.get("Name") or iid),
                                "artist": str(it.get("AlbumArtist") or ", ".join(it.get("Artists") or [])),
                                "year": it.get("ProductionYear"),
                                "source": "jellyfin",
                                "source_label": f"{srv_name} Music",
                                "server_id": srv_id,
                                "library": str(ml.get("Name") or "Music"),
                                "library_id": str(ml["ItemId"]),
                                "cover_url": f"/api/v1/media/cover?source=jellyfin&id={quote(iid)}&server_id={quote(srv_id)}",
                                "shell_url": base,
                                "open_url": f"{pub}/web/index.html#!/details?id={iid}",
                            })
                    # Tracks
                    t_params = {
                        "ParentId": str(ml["ItemId"]),
                        "Recursive": "true",
                        "IncludeItemTypes": "Audio",
                        "Limit": str(min(limit, 30)),
                        "StartIndex": str(offset),
                        "SortBy": "SortName",
                    }
                    if q_clean:
                        t_params["SearchTerm"] = q_clean
                    r_tr = requests.get(f"{base}/Items", params=t_params, headers=headers, timeout=8)
                    if r_tr.status_code == 200:
                        for it in (r_tr.json().get("Items") or []):
                            iid = str(it.get("Id") or "")
                            if not _SAFE_ID.fullmatch(iid):
                                continue
                            ticks = int(it.get("RunTimeTicks") or 0)
                            tracks.append({
                                "id": iid,
                                "title": str(it.get("Name") or iid),
                                "artist": str(it.get("AlbumArtist") or ", ".join(it.get("Artists") or [])),
                                "album": str(it.get("Album") or ""),
                                "duration_ms": ticks // 10_000 if ticks else 0,
                                "source": "jellyfin",
                                "source_label": f"{srv_name} Music",
                                "server_id": srv_id,
                                "library": str(ml.get("Name") or "Music"),
                                "cover_url": f"/api/v1/media/cover?source=jellyfin&id={quote(iid)}&server_id={quote(srv_id)}",
                                "stream_url": f"/api/v1/media/stream?source=jellyfin&id={quote(iid)}&server_id={quote(srv_id)}",
                            })
        except requests.RequestException:
            continue

    return {
        "sources": sources,
        "libraries": libraries,
        "albums": albums[:limit],
        "tracks": tracks[:limit],
        "total": len(albums) + len(tracks),
    }


def proxy_media_cover(service, *, source: str, item_id: str,
                      server_id: str = "") -> tuple[int, str, bytes]:
    """Proxy a cover thumbnail from a configured Komga, Plex, or Jellyfin server."""
    if not _SAFE_ID.fullmatch(item_id):
        return 400, "application/json", b'{"error":"invalid media id"}'
    cfg = _find_server(service, source, server_id)
    if cfg is None:
        return 404, "application/json", b'{"error":"media server not configured"}'
    base = str(cfg["url"]).rstrip("/")
    src = source.lower()
    try:
        if src == "komga":
            headers, auth = _komga_auth(cfg)
            headers["Accept"] = "image/*, */*"
            r = requests.get(f"{base}/api/v1/series/{item_id}/thumbnail", headers=headers, auth=auth, timeout=8)
            if r.status_code == 404:
                r = requests.get(f"{base}/api/v1/books/{item_id}/thumbnail", headers=headers, auth=auth, timeout=8)
        elif src == "plex":
            headers = _plex_headers(cfg)
            headers["Accept"] = "image/*, */*"
            r = requests.get(f"{base}/library/metadata/{item_id}/thumb", headers=headers, timeout=8)
        elif src == "jellyfin":
            headers = _jf_headers(cfg)
            headers["Accept"] = "image/*, */*"
            r = requests.get(f"{base}/Items/{item_id}/Images/Primary?maxWidth=400", headers=headers, timeout=8)
        else:
            return 400, "application/json", b'{"error":"unsupported media source"}'
        if r.status_code != 200:
            return r.status_code, "application/json", b'{"error":"cover unavailable"}'
        ctype = r.headers.get("Content-Type") or "image/jpeg"
        return 200, ctype, r.content[:_MAX_COVER_BYTES]
    except requests.RequestException:
        return 502, "application/json", b'{"error":"media server unreachable"}'


def proxy_media_stream(service, *, source: str, item_id: str,
                       server_id: str = "", range_header: str = "") -> tuple[int, str, bytes, dict[str, str]]:
    """Proxy a playable audio track from a configured Plex or Jellyfin server."""
    if not _SAFE_ID.fullmatch(item_id):
        return 400, "application/json", b'{"error":"invalid media id"}', {}
    cfg = _find_server(service, source, server_id)
    if cfg is None:
        return 404, "application/json", b'{"error":"media server not configured"}', {}
    base = str(cfg["url"]).rstrip("/")
    src = source.lower()
    try:
        if src == "plex":
            headers = _plex_headers(cfg)
            meta_r = requests.get(f"{base}/library/metadata/{item_id}", headers=headers, timeout=8)
            if meta_r.status_code != 200:
                return meta_r.status_code, "application/json", b'{"error":"track not found"}', {}
            meta = ((meta_r.json().get("MediaContainer") or {}).get("Metadata") or [{}])[0]
            part_key = ""
            for media in (meta.get("Media") or []):
                for part in (media.get("Part") or []):
                    if part.get("key"):
                        part_key = str(part["key"])
                        break
                if part_key:
                    break
            if not part_key or not part_key.startswith("/library/parts/"):
                return 404, "application/json", b'{"error":"no playable audio part"}', {}
            stream_headers = dict(headers)
            if range_header:
                stream_headers["Range"] = range_header
            r = requests.get(f"{base}{part_key}", headers=stream_headers, timeout=20)
        elif src == "jellyfin":
            headers = _jf_headers(cfg)
            if range_header:
                headers["Range"] = range_header
            qs = urlencode({"static": "true", "api_key": _clean_secret(cfg.get("api_key"))})
            r = requests.get(f"{base}/Audio/{item_id}/stream?{qs}", headers=headers, timeout=20)
        else:
            return 400, "application/json", b'{"error":"unsupported stream source"}', {}
        if r.status_code not in (200, 206):
            return r.status_code, "application/json", b'{"error":"audio stream unavailable"}', {}
        ctype = r.headers.get("Content-Type") or "audio/mpeg"
        extra = {}
        for h in ("Content-Range", "Accept-Ranges"):
            if r.headers.get(h):
                extra[h] = r.headers[h]
        return r.status_code, ctype, r.content[:_MAX_STREAM_BYTES], extra
    except requests.RequestException:
        return 502, "application/json", b'{"error":"media server unreachable"}', {}
