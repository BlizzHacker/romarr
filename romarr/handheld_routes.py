"""HTTP routes for the Handheld Sync plugin and the built-in plugin switch.

Every route sits behind app.py's authentication gate, like every other
``/api/v1`` route, and bodies are capped by the caller (64 KiB; 4 MiB for the list tools). Handheld
routes answer 404 with a short explanation while the plugin is switched off.
Long work (anything that reads RomM at length, writes a projection or runs
rclone) starts a job and answers at once; ``GET /api/v1/handheld/job`` then
reports its progress and result. No response ever contains a password or
token.
"""

from __future__ import annotations

import logging

from . import builtin_plugins
from .handheld_deploy import DeployError
from .handheld_romm import RommError
from .handheld_sync import SLUG, Busy, SyncError, get

log = logging.getLogger(__name__)
PREFIX = "/api/v1/handheld/"


def _s(body: dict, key: str) -> str:
    value = body.get(key, "")
    return value if isinstance(value, str) else ""


def _which(body: dict) -> str | None:
    value = _s(body, "endpoint")
    return value if value in ("lan", "wan") else None


GET_ROUTES = {
    "/api/v1/handheld/status": lambda h, q: h.status(),
    "/api/v1/handheld/presets": lambda h, q: h.presets(q.get("kind") or None),
    "/api/v1/handheld/mappings": lambda h, q: {"tables": h.mappings.list()},
    "/api/v1/handheld/mapping": lambda h, q: {"name": q.get("name", ""),
                                              "text": h.mappings.read(q.get("name", ""))},
    "/api/v1/handheld/protected": lambda h, q: {"text": h.mappings.protected_text()},
    "/api/v1/handheld/job": lambda h, q: h.job(),
    "/api/v1/handheld/health": lambda h, q: h.health(),
    "/api/v1/handheld/projections": lambda h, q: {"projections": h.projections()},
    "/api/v1/handheld/inventory": lambda h, q: {"name": q.get("name", ""),
                                                "text": h.inventory(q.get("name", ""))},
}

POST_ROUTES = {
    "/api/v1/handheld/settings": lambda h, b: h.save_settings(b),
    "/api/v1/handheld/presets/save": lambda h, b: h.save_preset(b),
    "/api/v1/handheld/presets/delete": lambda h, b: h.delete_preset(b),
    "/api/v1/handheld/presets/copy": lambda h, b: h.copy_preset(b),
    "/api/v1/handheld/presets/password": lambda h, b: h.set_password(b),
    "/api/v1/handheld/mappings/save": lambda h, b: h.mappings.save(_s(b, "name"), _s(b, "text")),
    "/api/v1/handheld/mappings/delete": lambda h, b: h.mappings.delete(_s(b, "name")),
    "/api/v1/handheld/mappings/restore": lambda h, b: h.mappings.restore(_s(b, "name")),
    "/api/v1/handheld/protected/save": lambda h, b: h.mappings.save_protected(_s(b, "text")),
    "/api/v1/handheld/protected/restore": lambda h, b: h.mappings.restore_protected(),
    "/api/v1/handheld/project": lambda h, b: (
        h.run_rom_projection(_s(b, "name"), apply=b.get("apply") is True)
        if _s(b, "kind") != "bios" else
        h.run_bios_projection(_s(b, "name"), apply=b.get("apply") is True)),
    "/api/v1/handheld/deploy": lambda h, b: h.run_deploy(
        _s(b, "kind"), _s(b, "name"), dry_run=b.get("dry_run") is not False, which=_which(b)),
    "/api/v1/handheld/deploy/test": lambda h, b: h.run_test(_s(b, "kind"), _s(b, "name"), _which(b)),
    "/api/v1/handheld/tools": lambda h, b: h.run_tool(b),
    "/api/v1/handheld/audit": lambda h, b: h.run_audit(b),
    "/api/v1/handheld/job/cancel": lambda h, b: h.cancel(),
    "/api/v1/handheld/job/reset": lambda h, b: h.reset(),
    "/api/v1/handheld/purge": lambda h, b: h.purge(),
}

#: Every path served here, for the OpenAPI drift test (`openapi.served_routes`).
GET_PATHS = tuple(GET_ROUTES)
POST_PATHS = tuple(POST_ROUTES)


def _call(table: dict, service, path: str, arg: dict) -> tuple[int, dict]:
    handler = table.get(path)
    if handler is None:
        return 404, {"error": "not found"}
    sync = get(service)
    if not sync.enabled():
        return 404, {"error": "Handheld Sync is switched off. Turn it on under Hub > Handheld Sync."}
    try:
        return 200, handler(sync, arg)
    except Busy as err:
        return 409, {"error": str(err)}
    except (SyncError, DeployError, RommError, FileNotFoundError) as err:
        return 400, {"error": str(err) or "not found"}
    except (KeyError, TypeError, ValueError) as err:
        return 400, {"error": f"invalid request: {err}"}
    except OSError as err:
        # A disk problem (full, read-only, permissions): say so, never "Saved".
        return 500, {"error": err.strerror or str(err)}


def get_route(service, path: str, query: dict) -> tuple[int, dict]:
    return _call(GET_ROUTES, service, path, query)


def post_route(service, path: str, body: dict) -> tuple[int, dict]:
    return _call(POST_ROUTES, service, path, body)


# -- built-in plugins -----------------------------------------------------------


def builtin_catalogue(service) -> dict:
    return {"plugins": builtin_plugins.catalogue(service.store.settings)}


def builtin_toggle(service, body: dict) -> tuple[int, dict]:
    slug = _s(body, "slug")
    if not isinstance(body.get("enabled"), bool):
        return 400, {"error": "enabled must be true or false"}
    try:
        table = builtin_plugins.set_enabled(service.store.settings, slug, body["enabled"])
    except KeyError:
        return 404, {"error": f"No built-in plugin called {slug!r}"}
    service.store.update_settings({builtin_plugins.SETTINGS_KEY: table})
    if slug == SLUG and body["enabled"]:
        get(service).mappings.seed()
    return 200, builtin_plugins.describe(service.store.settings, slug)
