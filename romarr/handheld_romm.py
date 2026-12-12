"""The RomM API calls Handheld Sync makes, and nothing more.

Reads: platforms, ROMs (paged), manual and smart collections, firmware and a
firmware file's bytes. Writes: exactly two, both additive -- create a manual
collection, and add ROMs to the collection just created. Nothing here edits,
renames or deletes anything in RomM; that is the promise the collection tools
make, and keeping the write surface to two calls is how it is kept.

Credentials come from ROMarr's own RomM library (its API token, or tokens from
its username and password), or from a URL and token saved for the plugin.
With a username and password the plugin asks RomM for its own read token with
``firmware.read`` (the library's token has no reason to carry it), and for a
separate ``collections.write`` token only when it is about to write. RomM
answers 403 without the right scope and the error names it.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Iterable
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)

#: RomM 5.5 caps a page at 1000; 500 keeps each response small.
PAGE = 500
#: Smallest RomM release whose arcade layout (fbneo, fba, mame, neogeomvs as
#: their own platforms) and collection-roms endpoint this plugin relies on.
MIN_VERSION = (5, 5, 2)

READ_SCOPES = "platforms.read roms.read firmware.read collections.read"
WRITE_SCOPES = READ_SCOPES + " collections.write"


class RommError(RuntimeError):
    """RomM refused or could not be reached; the message is safe to show.

    ``status`` is RomM's HTTP status, or None when RomM was not reached.
    """

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RommApi:
    """A small client over one RomM, with a bearer token supplied by the caller."""

    def __init__(self, base_url: str, token: Callable[[bool], str | None], *,
                 session: requests.Session | None = None, timeout: int = 30):
        self.base_url = str(base_url or "").rstrip("/")
        self._token = token
        self._session = session or requests.Session()
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _headers(self, write: bool = False) -> dict:
        token = self._token(write)
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, path: str, *, write: bool = False, **kw):
        if not self.base_url:
            raise RommError("RomM is not configured")
        try:
            response = self._session.request(method, self.base_url + path,
                                             headers=self._headers(write),
                                             timeout=kw.pop("timeout", self.timeout), **kw)
        except requests.RequestException as exc:
            raise RommError(f"RomM could not be reached ({exc.__class__.__name__})") from exc
        if response.status_code == 403 and write:
            raise RommError("RomM refused the write (403): the token needs the "
                            "collections.write scope", 403)
        if response.status_code == 403 and path.startswith("/api/firmware"):
            raise RommError("RomM refused the firmware read (403): the account or "
                            "token needs the firmware.read scope", 403)
        if not response.ok:
            raise RommError(f"RomM answered {response.status_code} for {method} "
                            f"{path.split('?')[0]}", response.status_code)
        return response

    def get(self, path: str, **params):
        return self._request("GET", path, params=params or None).json()

    # -- reads -----------------------------------------------------------------

    def version(self) -> str:
        """RomM's version, or "" when it answers without one.

        When neither endpoint answers at all, RomM's own error is raised, so a
        health check shows "could not be reached" or "401" rather than an
        unknown version.
        """
        last: RommError | None = None
        answered = False
        for path in ("/api/heartbeat", "/api/config"):
            try:
                data = self.get(path)
            except RommError as exc:
                last = exc
                continue
            answered = True
            if isinstance(data, dict):
                system = data.get("SYSTEM") if isinstance(data.get("SYSTEM"), dict) else {}
                found = system.get("VERSION") or data.get("VERSION") or data.get("version")
                if found:
                    return str(found)
        if not answered and last is not None:
            raise last
        return ""

    def platforms(self) -> list[dict]:
        data = self.get("/api/platforms")
        items = data.get("items", []) if isinstance(data, dict) else data
        return sorted((p for p in items or [] if isinstance(p, dict)),
                      key=lambda p: str(p.get("slug") or p.get("fs_slug") or "").lower())

    def roms(self, *, platform_ids: Iterable[int] | None = None,
             progress: Callable[[int, int | None], None] | None = None) -> list[dict]:
        """Every ROM (or the ROMs of some platforms), lightweight rows only."""
        out: list[dict] = []
        offset = 0
        base = {"limit": PAGE, "order_by": "id", "with_char_index": "false",
                "with_filter_values": "false", "with_provider_metadata": "false"}
        ids = [int(i) for i in platform_ids or []]
        while True:
            params = {**base, "offset": offset}
            if ids:
                params["platform_ids"] = ids
            page = self.get("/api/roms", **params)
            if isinstance(page, list):
                out.extend(r for r in page if isinstance(r, dict))
                break
            items = [r for r in (page or {}).get("items", []) if isinstance(r, dict)]
            out.extend(items)
            total = page.get("total")
            offset += len(items)
            if progress:
                progress(len(out), int(total) if total is not None else None)
            if len(items) < PAGE or (total is not None and offset >= int(total)):
                break
        return out

    def collections(self) -> list[dict]:
        """Manual and smart collections as {id, name, kind, rom_ids}."""
        out = []
        for kind, path in (("manual", "/api/collections"), ("smart", "/api/collections/smart")):
            try:
                data = self.get(path)
            except RommError as exc:
                if kind == "smart" and exc.status in (404, 405):
                    continue  # older RomM has no smart collections
                # Anything else (503, a timeout) must not read as "no smart
                # collections": a filter on one would then select nothing and
                # an apply would remove what it projected before.
                raise
            for col in (data.get("items", []) if isinstance(data, dict) else data) or []:
                if not isinstance(col, dict) or col.get("id") is None:
                    continue
                ids = col.get("rom_ids")
                if ids is None and isinstance(col.get("roms"), list):
                    ids = [r.get("id") for r in col["roms"] if isinstance(r, dict)]
                out.append({"id": col["id"], "key": f"{kind}:{col['id']}",
                            "name": str(col.get("name") or ""), "kind": kind,
                            "rom_ids": sorted({int(i) for i in ids or [] if str(i).isdigit()})})
        return out

    def firmware(self, platforms: list[dict] | None = None) -> list[dict]:
        plats = platforms if platforms is not None else self.platforms()
        by_id = {p.get("id"): p for p in plats}
        data = self.get("/api/firmware")
        items = data.get("items", []) if isinstance(data, dict) else data
        out = []
        for fw in items or []:
            if not isinstance(fw, dict):
                continue
            plat = by_id.get(fw.get("platform_id")) or {}
            slug = str(fw.get("platform_slug") or plat.get("slug") or "").strip()
            fs_slug = str(plat.get("fs_slug") or slug)
            out.append({**fw, "platform_slug": slug, "platform_fs_slug": fs_slug})
        return out

    def firmware_bytes(self, fw: dict) -> bytes:
        name = str(fw.get("file_name") or "")
        fid = fw.get("id")
        if fid is None or not name:
            raise RommError("firmware entry without id or file name")
        for path in (f"/api/firmware/{int(fid)}/content/{quote(name)}",
                     f"/api/firmware/{int(fid)}/content"):
            try:
                return self._request("GET", path, timeout=120).content
            except RommError as exc:
                if "404" in str(exc):
                    continue
                raise
        raise RommError(f"RomM has no downloadable file for firmware {name}")

    # -- the only two writes ---------------------------------------------------

    def create_collection(self, name: str, description: str = "") -> dict:
        name = str(name or "").strip()
        if not name:
            raise RommError("Give the new collection a name")
        response = self._request(
            "POST", "/api/collections", write=True,
            params={"is_public": "false", "is_favorite": "false"},
            files={"name": (None, name), "description": (None, str(description or ""))})
        created = response.json()
        if not isinstance(created, dict) or not created.get("id"):
            raise RommError("RomM did not return the new collection")
        return created

    def add_to_collection(self, collection_id: int, rom_ids: Iterable[int], *,
                          batch: int = 500) -> int:
        ids = sorted({int(i) for i in rom_ids})
        added = 0
        for start in range(0, len(ids), batch):
            chunk = ids[start:start + batch]
            self._request("POST", f"/api/collections/{int(collection_id)}/roms",
                          write=True, json={"rom_ids": chunk}, timeout=60)
            added += len(chunk)
        return added


def version_tuple(text: str) -> tuple[int, ...]:
    parts = []
    for piece in str(text or "").lstrip("v").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def from_service(service, settings: dict | None = None) -> RommApi:
    """A client for the plugin: its own URL and token if saved, else ROMarr's RomM."""
    settings = settings or {}
    url = str(settings.get("romm_url") or "").strip()
    token = str(settings.get("romm_api_token") or "").strip()
    if url:
        return RommApi(url, lambda write: token)
    romm = getattr(service, "romm", None)
    config = getattr(romm, "_config", None)
    base = str(getattr(config, "base_url", "") or "")
    if not base or not hasattr(romm, "token"):
        return RommApi("", lambda write: None)
    api_token = str(getattr(config, "api_token", "") or "")
    cache: dict[str, str] = {}
    refused: set[str] = set()

    def supply(write: bool) -> str | None:
        if api_token:
            return api_token
        # RomM 5.x enforces firmware.read, which ROMarr's ordinary library
        # token lacks. Request separate read and write scopes so read-only
        # users keep BIOS access without being granted collection writes.
        scope = WRITE_SCOPES if write else READ_SCOPES
        token = cache.get(scope, "")
        if token and not _expiring(token):
            return token
        if scope not in refused:
            token, final = _password_grant(base, config, scope)
            if token:
                cache[scope] = token
                return token
            if final:  # RomM said no; a timeout or a 5xx is asked again next time
                refused.add(scope)
        # Reads fall back to the library's own token, which covers platforms,
        # ROMs and collections; only firmware then needs the scope RomM refused.
        return None if write else romm.token()

    return RommApi(base, supply)


def _expiring(token: str, margin: int = 60) -> bool:
    """Whether a JWT's ``exp`` is within ``margin`` seconds (unread: never)."""
    from .clients import Romm
    expiry = Romm._jwt_expiry(token)
    return expiry is not None and expiry - time.time() < margin


def _password_grant(base: str, config, scope: str) -> tuple[str | None, bool]:
    """(token, final): ``final`` is True when RomM's answer will not change
    on a retry (no credentials, or a 4xx refusal); a network error, a 429 or
    a 5xx is worth asking again."""
    user, password = getattr(config, "username", ""), getattr(config, "password", "")
    if not (user and password):
        return None, True
    try:
        response = requests.post(f"{base.rstrip('/')}/api/token", timeout=30,
                                 data={"grant_type": "password", "username": user,
                                       "password": password, "scope": scope})
    except requests.RequestException:
        return None, False
    if not response.ok:
        # Never log the body: a refused grant can echo the credentials back.
        log.warning("romm refused a token for %s (status %s)", scope, response.status_code)
        return None, 400 <= response.status_code < 500 and response.status_code != 429
    try:
        token = response.json().get("access_token")
    except (ValueError, AttributeError):
        return None, False
    return (str(token) if token else None), bool(token)
