"""The HTTP face of format planning: preview, run, and cleanup.

Three verbs, deliberately separate:

  * ``preview`` -- read-only. What each file would become for a platform and
    player, what cannot be done and why, estimated savings.
  * ``run``     -- a dry run unless the body says ``"dry_run": false``. A real
    run converts and verifies; it never removes an original.
  * ``cleanup`` -- removes the originals of one recorded run, and only with
    ``"authorize": true`` in the body.

Every folder in a request is confined to the library, download and data
folders the operator configured (`path_guard`), because a run writes and a
cleanup deletes.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import (compressatorium_plugin, format_catalog, format_convert, format_plan,
               format_upstream)
from .compressatorium import CompressatoriumClient, CompressatoriumConfig
from .format_catalog import FORMATS
from .path_guard import confined, env_roots
from .store import Event
from .version import VERSION

log = logging.getLogger(__name__)

Response = tuple[int, dict]


def _roots(service) -> list[str]:
    return list(service._host_roots()) + env_roots(service._env, "ROMARR_IMPORT_ROOTS")


def _folder(service, value: Any, what: str) -> tuple[Path | None, Response | None]:
    text = str(value or "").strip()
    if not text:
        return None, (400, {"error": f"{what} is required"})
    try:
        return Path(confined(text, _roots(service))), None
    except ValueError:
        return None, (403, {"error": f"{what} is outside the folders ROMarr is "
                                     "configured to use (libraries, downloads, "
                                     "data, ROMARR_IMPORT_ROOTS)"})


def _client(service) -> CompressatoriumClient | None:
    url, key, _source = compressatorium_plugin.connection(service._env)
    if not url:
        return None
    return CompressatoriumClient(CompressatoriumConfig(base_url=url, api_key=key))


def manifest_dir(service) -> Path:
    return Path(service.store.path).parent / "conversions"


def formats(query: dict) -> Response:
    """GET /api/v1/conversion/formats: the recommendation table."""
    platform = (query.get("platform") or [""])[0].strip()
    player = (query.get("player") or [""])[0].strip()
    if not platform:
        return 200, {"platforms": format_catalog.platforms(),
                     "upstream": format_catalog.upstream(),
                     "upstream_rows": {row: sorted(families) for row, families in
                                       format_upstream.current_rows().items()},
                     "formats": {k: {"label": f.label, "writable": f.writable,
                                     "why_not": f.unsupported} for k, f in FORMATS.items()},
                     "note": "upstream_rows are the rom-converto rows the table follows, with the "
                             "format families ROMarr recommends for each. Pass ?platform= for "
                             "the players and formats of one platform. "
                             "Cartridge platforms share one archive recommendation."}
    return 200, format_plan.recommendation(platform, player)


def _options(service, body: dict) -> tuple[dict | None, Response | None]:
    root, bad = _folder(service, body.get("directory"), "directory")
    if bad:
        return None, bad
    out = None
    if body.get("output_dir"):
        out, bad = _folder(service, body["output_dir"], "output_dir")
        if bad:
            return None, bad
    for key in ("platform", "player", "format"):
        if body.get(key) is not None and not isinstance(body[key], str):
            return None, (400, {"error": f"{key} must be a string"})
    return {"root": root, "output_dir": out,
            "platform": str(body.get("platform") or "").strip(),
            "player": str(body.get("player") or "").strip(),
            "format": str(body.get("format") or "").strip()}, None


def _plan(service, opts: dict, *, check_service: bool = True):
    client = _client(service) if check_service else None
    available = client.available_tools() if client is not None else None
    result = format_plan.plan(opts["root"], platform=opts["platform"],
                              player=opts["player"], output_dir=opts["output_dir"],
                              available_tools=available, format_override=opts["format"])
    return result, client


def preview(service, body: Any) -> Response:
    """POST /api/v1/conversion/preview: read-only."""
    if not isinstance(body, dict):
        return 400, {"error": "a JSON object is required"}
    opts, bad = _options(service, body)
    if bad:
        return bad
    result, _ = _plan(service, opts)
    return 200, {"read_only": True, **result.to_dict()}


def run(service, body: Any) -> Response:
    """POST /api/v1/conversion/run: a dry run unless dry_run is exactly false."""
    if not isinstance(body, dict):
        return 400, {"error": "a JSON object is required"}
    opts, bad = _options(service, body)
    if bad:
        return bad
    result, client = _plan(service, opts)
    if body.get("dry_run", True) is not False:
        return 200, {"dry_run": True, "read_only": True, **result.to_dict(),
                     "next": "send the same request with dry_run: false to convert "
                             "and verify; originals are not touched by a run"}
    if client is None:
        return 409, {"error": "no Compressatorium service is configured, so "
                              "nothing can be converted", "dry_run": False}
    only = body.get("only")
    if only is not None and not (isinstance(only, list) and all(isinstance(x, str) for x in only)):
        return 400, {"error": "only must be a list of source paths"}
    report = format_convert.run_plan(
        result, client, manifest_dir(service), only=only, romarr_version=VERSION,
        create_playlists=body.get("create_playlists") is True)
    counts = report.to_dict()["counts"]
    service.store.record(Event(
        kind="convert", game=f"batch: {opts['root']}", platform=result.platform,
        detail=", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"))
    return (200 if not report.error else 502), {"dry_run": False, **report.to_dict()}


def runs(service, query: dict) -> Response:
    """GET /api/v1/conversion/runs: recorded runs, or one in full with ?id=."""
    run_id = (query.get("id") or [""])[0].strip()
    if not run_id:
        return 200, {"runs": format_convert.list_runs(manifest_dir(service))}
    data = format_convert.load_run(manifest_dir(service), run_id)
    return (200, data) if data else (404, {"error": "no such run"})


def cleanup(service, body: Any) -> Response:
    """POST /api/v1/conversion/cleanup: remove a verified run's originals."""
    if not isinstance(body, dict):
        return 400, {"error": "a JSON object is required"}
    only = body.get("only")
    if only is not None and not (isinstance(only, list) and all(isinstance(x, str) for x in only)):
        return 400, {"error": "only must be a list of source paths"}
    out = format_convert.cleanup(manifest_dir(service), str(body.get("run_id") or ""),
                                 authorize=body.get("authorize") is True, only=only,
                                 roots=_roots(service))
    if not out.get("ok"):
        refused = "authorization" in out.get("error", "")
        return (403 if refused else 404), out
    removed = sum(1 for r in out["results"] if r["status"] == "removed")
    service.store.record(Event(
        kind="convert", game=f"cleanup: {out['run_id']}", platform="",
        detail=f"originals removed for {removed} of {len(out['results'])} item(s)"))
    return 200, out
