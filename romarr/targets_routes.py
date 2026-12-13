"""HTTP routes for the "send to" targets (``/api/v1/targets``).

Every route sits behind app.py's authentication gate like every other
``/api/v1`` route, and POST bodies are capped at 64 KiB by the caller. A
target that is switched off answers 404, so turning one off closes its routes
as well as its card. Sending runs in the background; ``GET
/api/v1/targets/job`` reports its progress. ``/api/v1/targets/bundle`` is the
one route that answers with a file (a zip) instead of JSON.
"""

from __future__ import annotations

import logging

from .targets.service import TargetError, for_service

log = logging.getLogger(__name__)

PREFIX = "/api/v1/targets"

GET_ROUTES = {
    "/api/v1/targets": lambda s, q: s.catalogue(),
    "/api/v1/targets/job": lambda s, q: s.job(),
}

POST_ROUTES = {
    "/api/v1/targets/save": lambda s, b: s.save(b),
    "/api/v1/targets/plan": lambda s, b: s.preview(b),
    "/api/v1/targets/send": lambda s, b: s.send(b),
    "/api/v1/targets/job/cancel": lambda s, b: s.cancel(),
}

#: Answers with a zip rather than JSON; app.py sends it as a download.
BUNDLE = "/api/v1/targets/bundle"

GET_PATHS = list(GET_ROUTES)
POST_PATHS = list(POST_ROUTES) + [BUNDLE]


def _call(table: dict, service, path: str, arg: dict) -> tuple[int, dict]:
    handler = table.get(path)
    if handler is None:
        return 404, {"error": "unknown send-to route"}
    try:
        return 200, handler(for_service(service), arg)
    except TargetError as err:
        return err.code, {"error": str(err)}
    except ValueError as err:
        return 400, {"error": str(err)}
    except Exception:
        log.exception("send-to route %s failed", path)
        return 500, {"error": "The send-to request failed; the log has the details"}


def get_route(service, path: str, query: dict) -> tuple[int, dict]:
    return _call(GET_ROUTES, service, path, query)


def post_route(service, path: str, body: dict) -> tuple[int, dict]:
    return _call(POST_ROUTES, service, path, body)


def bundle_route(service, body: dict) -> tuple[int, dict | tuple[str, bytes]]:
    """(200, (filename, zip bytes)) or (code, error dict)."""
    try:
        return 200, for_service(service).bundle(body)
    except TargetError as err:
        return err.code, {"error": str(err)}
    except ValueError as err:
        return 400, {"error": str(err)}
    except Exception:
        log.exception("send-to bundle failed")
        return 500, {"error": "The bundle could not be built; the log has the details"}
