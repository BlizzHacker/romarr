"""Unified multi-downloader progress monitor for the ROMarr dashboard.

Polls every configured download client in parallel inside a bounded deadline,
normalizes progress/speed/ETA/size/state across all 41+ supported client types,
correlates live transfers with ROMarr's queue rows, and caches snapshots briefly
so rapid dashboard refreshes never overload external daemons.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from dataclasses import asdict
from datetime import datetime, timezone
import atexit
import logging
import math
import threading
import time
from typing import Any

from .downloaders import (
    _without_url_secrets,
    active_torrent_queue_hash,
    torrent_queue_hash,
)

log = logging.getLogger(__name__)

_CACHE_TTL_S = 3.0
_POLL_BUDGET_S = 2.5
_MAX_WORKERS = 8
_MAX_ITEMS_PER_CLIENT = 500
_MAX_RAW_ITEMS = 10_000
_MAX_ETA_S = 8_640_000

_POLL_LOCK = threading.RLock()
_POLL_POOL: ThreadPoolExecutor | None = None
_POLL_IN_FLIGHT: dict[int, Future] = {}


def _shutdown_poll_pool() -> None:
    global _POLL_POOL
    with _POLL_LOCK:
        pool = _POLL_POOL
        _POLL_POOL = None
        _POLL_IN_FLIGHT.clear()
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


atexit.register(_shutdown_poll_pool)

_IN_FLIGHT_QUEUE_STATES = frozenset({"grabbed", "downloading", "queued", "importing"})

_STATE_MAP: dict[str, str] = {
    "downloading": "downloading",
    "forceddl": "downloading",
    "active": "downloading",
    "metadl": "downloading",
    "downloading_metadata": "downloading",
    "fetching": "downloading",
    "stalleddl": "stalled",
    "stalled": "stalled",
    "queueddl": "queued",
    "queued": "queued",
    "waiting": "queued",
    "pending": "queued",
    "allocating": "queued",
    "queued_for_checking": "queued",
    "pauseddl": "paused",
    "paused": "paused",
    "stoppeddl": "paused",
    "stopped": "paused",
    "checkingdl": "checking",
    "checkingup": "checking",
    "checkingresumedata": "checking",
    "checking": "checking",
    "hash_checking": "checking",
    "verifying": "checking",
    "queuedpp": "unpacking",
    "unpacking": "unpacking",
    "extracting": "unpacking",
    "repairing": "unpacking",
    "finishing": "unpacking",
    "moving": "unpacking",
    "importing": "importing",
    "downloaded": "completed",
    "complete": "completed",
    "completed": "completed",
    "finished": "completed",
    "done": "completed",
    "uploading": "completed",
    "forcedup": "completed",
    "stalledup": "completed",
    "queuedup": "completed",
    "pausedup": "completed",
    "stoppedup": "completed",
    "seeding": "completed",
    "error": "error",
    "failed": "error",
    "missingfiles": "error",
    "import-failed": "error",
}

_STATE_SORT_RANK: dict[str, int] = {
    "downloading": 0,
    "importing": 1,
    "unpacking": 2,
    "checking": 3,
    "stalled": 4,
    "queued": 5,
    "paused": 6,
    "error": 7,
    "completed": 8,
    "unknown": 9,
}

_ACTIVE_STATES = frozenset({
    "downloading", "importing", "unpacking", "checking", "stalled", "queued", "paused",
})


def normalize_state(raw_state: Any, *, progress: float | None = None,
                    speed: int = 0) -> str:
    """Map heterogeneous client state labels into a small canonical vocabulary."""
    key = str(raw_state or "").strip().lower().replace(" ", "_")
    mapped = _STATE_MAP.get(key)
    if mapped:
        return mapped
    if "error" in key or "fail" in key:
        return "error"
    if "unpack" in key or "extract" in key or "repair" in key:
        return "unpacking"
    if "check" in key or "verif" in key:
        return "checking"
    if "pause" in key or "stop" in key:
        return "paused"
    if "stall" in key:
        return "stalled"
    if "queue" in key or "wait" in key or "pend" in key:
        return "queued"
    if "seed" in key or "upload" in key or "done" in key or "complete" in key or "finish" in key:
        return "completed"
    if "down" in key or speed > 0:
        return "downloading"
    if progress is not None and progress >= 100.0:
        return "completed"
    return "unknown"


def _clean_percent(value: Any, *, fraction_hint: bool = False) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    if fraction_hint and 0.0 <= num <= 1.0:
        num *= 100.0
    return round(max(0.0, min(100.0, num)), 1)


def _clean_int(value: Any, *, maximum: int | None = None, allow_zero: bool = True) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    val = int(num)
    if val < 0 or (not allow_zero and val == 0):
        return None
    if maximum is not None and val >= maximum:
        return None
    return val


def _client_meta(client: Any) -> dict[str, Any]:
    cid = str(getattr(client, "romarr_id", "") or getattr(client, "config_id", "") or "").strip()
    ctype = str(getattr(client, "romarr_type", "") or type(client).__name__).strip().lower()
    cname = str(getattr(client, "romarr_name", "") or getattr(client, "name", "") or ctype or "Client").strip()
    protocol = str(getattr(client, "protocol", "") or "").strip().lower()
    configured = bool(getattr(client, "configured", True))
    return {
        "id": cid or f"{ctype}:{id(client)}",
        "name": cname,
        "type": ctype,
        "protocol": protocol,
        "configured": configured,
    }


def _cap_client_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prioritize live/non-completed transfers before applying the per-client cap."""
    if len(items) <= _MAX_ITEMS_PER_CLIENT:
        return items
    live = [item for item in items if item["state"] != "completed"]
    done = [item for item in items if item["state"] == "completed"]
    return (live + done)[:_MAX_ITEMS_PER_CLIENT]


def _normalize_progress_map(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw_key, entry in list(raw.items())[:_MAX_RAW_ITEMS]:
        if not isinstance(entry, dict):
            continue
        key = str(raw_key or "").strip()
        pct = _clean_percent(entry.get("progress"))
        size = _clean_int(entry.get("size"), allow_zero=False)
        downloaded = _clean_int(entry.get("downloaded"))
        if pct is None and size and downloaded is not None:
            pct = round(max(0.0, min(100.0, (downloaded / size) * 100.0)), 1)
        speed = _clean_int(entry.get("speed")) or 0
        eta = _clean_int(entry.get("eta"), maximum=_MAX_ETA_S, allow_zero=False)
        if eta is None and speed > 0 and size and downloaded is not None and size > downloaded:
            est = int((size - downloaded) / speed)
            if 0 < est < _MAX_ETA_S:
                eta = est
        raw_state = entry.get("dl_state") or entry.get("state") or ""
        state = normalize_state(raw_state, progress=pct, speed=speed)
        detail = _without_url_secrets(str(entry.get("dl_detail") or entry.get("detail") or ""))[:300]
        name = str(entry.get("name") or "").strip()
        if not name and entry.get("_romarr_exact_title"):
            name = key
        tags = entry.get("tags")
        tag_list = [str(t).strip() for t in tags if str(t).strip()] if isinstance(tags, (list, tuple, set)) else []
        items.append({
            "key": key,
            "hash": str(entry.get("hash") or "").strip().lower(),
            "tags": tag_list,
            "name": name,
            "progress": pct,
            "speed": speed,
            "eta": eta,
            "size": size,
            "downloaded": downloaded,
            "state": state,
            "raw_state": str(raw_state)[:80],
            "detail": detail,
            "_romarr_exact_title": bool(entry.get("_romarr_exact_title")),
            "_romarr_exact_torrent_owner": bool(entry.get("_romarr_exact_torrent_owner")),
        })
    return _cap_client_items(items)


def _normalize_active_list(raw: list[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw[:_MAX_RAW_ITEMS]):
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("id") or entry.get("hash") or entry.get("name") or f"job-{idx}").strip()
        size = _clean_int(entry.get("size"), allow_zero=False)
        downloaded = _clean_int(entry.get("downloaded"))
        pct = _clean_percent(entry.get("progress"), fraction_hint=True)
        if pct is None and size and downloaded is not None:
            pct = round(max(0.0, min(100.0, (downloaded / size) * 100.0)), 1)
        speed = _clean_int(entry.get("dlspeed") if "dlspeed" in entry else entry.get("speed")) or 0
        eta = _clean_int(entry.get("eta"), maximum=_MAX_ETA_S, allow_zero=False)
        if eta is None and speed > 0 and size and downloaded is not None and size > downloaded:
            est = int((size - downloaded) / speed)
            if 0 < est < _MAX_ETA_S:
                eta = est
        raw_state = entry.get("state") or entry.get("dl_state") or ""
        if not raw_state:
            raw_state = (
                "downloading" if entry.get("worker_active")
                else ("completed" if (pct is not None and pct >= 100.0) else "queued")
            )
        state = normalize_state(raw_state, progress=pct, speed=speed)
        tags_raw = entry.get("tags")
        if isinstance(tags_raw, str):
            tag_list = [t.strip() for t in tags_raw.split(",") if t.strip()]
        elif isinstance(tags_raw, (list, tuple, set)):
            tag_list = [str(t).strip() for t in tags_raw if str(t).strip()]
        else:
            tag_list = []
        items.append({
            "key": key,
            "hash": str(entry.get("hash") or "").strip().lower(),
            "tags": tag_list,
            "name": str(entry.get("name") or "").strip(),
            "progress": pct,
            "speed": speed,
            "eta": eta,
            "size": size,
            "downloaded": downloaded,
            "state": state,
            "raw_state": str(raw_state)[:80],
            "detail": _without_url_secrets(str(entry.get("detail") or entry.get("dl_detail") or ""))[:300],
            "_romarr_exact_title": bool(not entry.get("id") and not entry.get("hash") and entry.get("name")),
            "_romarr_exact_torrent_owner": False,
        })
    return _cap_client_items(items)


def _poll_one_client(client: Any, deadline: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    meta = _client_meta(client)
    if not meta["configured"]:
        return {**meta, "ok": False, "error": ""}, []
    if time.monotonic() >= deadline:
        return {**meta, "ok": False, "error": "timed out"}, []
    try:
        monitor_fn = getattr(client, "monitor_jobs", None)
        if callable(monitor_fn):
            raw = monitor_fn(deadline=deadline)
            if isinstance(raw, dict):
                return {**meta, "ok": True, "error": ""}, _normalize_progress_map(raw)
            if isinstance(raw, list):
                return {**meta, "ok": True, "error": ""}, _normalize_active_list(raw)
            return {**meta, "ok": True, "error": ""}, []
        progress_fn = getattr(client, "progress", None)
        if callable(progress_fn):
            raw = progress_fn(deadline=deadline)
            if isinstance(raw, dict):
                return {**meta, "ok": True, "error": ""}, _normalize_progress_map(raw)
            return {**meta, "ok": True, "error": ""}, []
        active_fn = getattr(client, "active_downloads", None)
        if callable(active_fn):
            raw = active_fn()
            if isinstance(raw, list):
                return {**meta, "ok": True, "error": ""}, _normalize_active_list(raw)
            return {**meta, "ok": True, "error": ""}, []
        return {**meta, "ok": True, "error": ""}, []
    except Exception as exc:
        err = _without_url_secrets(str(exc) or exc.__class__.__name__)[:200]
        log.debug("download monitor poll failed for %s: %s", meta["name"], exc.__class__.__name__)
        return {**meta, "ok": False, "error": err}, []


def _match_queue_row(client_id: str, entry: dict[str, Any],
                     queue_rows: list[dict[str, Any]],
                     owners: dict[tuple[str, str], int],
                     titles: Counter[tuple[str, str]],
                     claimed_queue_idx: set[int]) -> dict[str, Any] | None:
    """Match one live client job back to its ROMarr queue row without fuzzy guessing."""
    key = entry["key"]
    key_low = key.lower()
    entry_hash = entry["hash"]
    tags = entry["tags"]
    hits: list[tuple[int, dict[str, Any]]] = []
    for idx, row in enumerate(queue_rows):
        if idx in claimed_queue_idx:
            continue
        row_client = str(row.get("download_client") or "")
        if row_client and row_client != client_id:
            continue
        did = str(row.get("download_id") or "")
        rid = str(row.get("release_id") or "")
        rel = str(row.get("release") or "")
        matched = False
        if did.startswith("qbit-tag:") or did.startswith("mdm-tag:"):
            tag_val = did.split(":", 1)[1]
            matched = bool(
                (tag_val and tag_val in tags)
                or (did.startswith("mdm-tag:") and key == did)
            )
        elif not did and entry["_romarr_exact_title"]:
            sole = titles[(row_client, rel)] == 1
            matched = bool(sole and rel and (key == rel or entry["name"] == rel))
        else:
            candidates = {did, did.lower(), rid[5:].lower() if rid.startswith("btih:") else ""} - {""}
            exact_hash = torrent_queue_hash(did, rid)
            sole_owner = owners.get((row_client, exact_hash), 0) == 1 if exact_hash else False
            if entry["_romarr_exact_torrent_owner"]:
                matched = bool(exact_hash and sole_owner and (key_low == exact_hash or entry_hash == exact_hash))
            else:
                matched = bool(
                    (key and key in candidates)
                    or (key_low and key_low in candidates)
                    or (entry_hash and entry_hash in candidates)
                    or (exact_hash and (key_low == exact_hash or entry_hash == exact_hash))
                )
        if matched:
            hits.append((idx, row))
    if len(hits) == 1:
        hit_idx, hit_row = hits[0]
        claimed_queue_idx.add(hit_idx)
        return hit_row
    return None


def _overall_progress(entries: list[dict[str, Any]]) -> float | None:
    sized = [(e["size"], e["progress"]) for e in entries
             if e.get("size") and e.get("progress") is not None]
    if sized and len(sized) == sum(1 for e in entries if e.get("progress") is not None):
        total_bytes = sum(sz for sz, _ in sized)
        if total_bytes > 0:
            return round(sum(sz * pct for sz, pct in sized) / total_bytes, 1)
    pcts = [e["progress"] for e in entries if e.get("progress") is not None]
    if not pcts:
        return None
    return round(sum(pcts) / len(pcts), 1)


def _empty_snapshot(enabled: bool) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": {
            "active_count": 0,
            "downloading_count": 0,
            "stalled_count": 0,
            "queued_count": 0,
            "paused_count": 0,
            "checking_count": 0,
            "unpacking_count": 0,
            "importing_count": 0,
            "completed_count": 0,
            "error_count": 0,
            "total_count": 0,
            "total_speed": 0,
            "total_speed_bps": 0,
            "overall_progress": None,
            "clients_total": 0,
            "clients_configured": 0,
            "clients_online": 0,
            "clients_active": 0,
        },
        "clients": [],
        "downloads": [],
    }


def _get_poll_pool() -> ThreadPoolExecutor:
    global _POLL_POOL
    if _POLL_POOL is None:
        _POLL_POOL = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="dl-monitor")
    return _POLL_POOL


def _poll_all_clients(clients: list[Any], deadline: float) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    if not clients:
        return []
    futures: dict[Future, int] = {}
    with _POLL_LOCK:
        pool = _get_poll_pool()
        for idx, client in enumerate(clients):
            cid_key = id(client)
            existing = _POLL_IN_FLIGHT.get(cid_key)
            if existing is not None and not existing.done():
                futures[existing] = idx
                continue
            fut = pool.submit(_poll_one_client, client, deadline)
            _POLL_IN_FLIGHT[cid_key] = fut

            def _clear_slot(done_fut: Future, key: int = cid_key) -> None:
                with _POLL_LOCK:
                    if _POLL_IN_FLIGHT.get(key) is done_fut:
                        _POLL_IN_FLIGHT.pop(key, None)

            fut.add_done_callback(_clear_slot)
            futures[fut] = idx

    remaining = max(0.0, deadline - time.monotonic())
    done, not_done = wait_futures(list(futures.keys()), timeout=remaining)
    results: list[tuple[dict[str, Any], list[dict[str, Any]]] | None] = [None] * len(clients)
    for fut in done:
        idx = futures[fut]
        try:
            results[idx] = fut.result(timeout=0)
        except Exception as exc:
            meta = _client_meta(clients[idx])
            err = _without_url_secrets(str(exc) or exc.__class__.__name__)[:200]
            results[idx] = ({**meta, "ok": False, "error": err}, [])
    for fut in not_done:
        idx = futures[fut]
        fut.cancel()
        meta = _client_meta(clients[idx])
        results[idx] = ({**meta, "ok": False, "error": "timed out"}, [])
    return [r for r in results if r is not None]


def monitor_snapshot(service: Any, *, force: bool = False,
                     client_filter: str = "") -> dict[str, Any]:
    """Return a normalized real-time download progress snapshot across all clients."""
    if callable(getattr(service, "downloads_allowed", None)) and not service.downloads_allowed():
        return _empty_snapshot(enabled=False)

    now = time.monotonic()
    clients = list(getattr(service, "clients", ()) or ())
    generation = tuple((id(c), _client_meta(c)["id"]) for c in clients)

    with service._lock:
        cache = getattr(service, "_dl_monitor_cache", (0.0, [], ()))
        if cache[2] != generation:
            cache = (0.0, [], generation)
        refresh = (force or (now - cache[0] >= _CACHE_TTL_S)) and not getattr(service, "_dl_monitor_refresh", False)
        if refresh:
            service._dl_monitor_refresh = True

    if refresh:
        deadline = time.monotonic() + _POLL_BUDGET_S
        try:
            polled = _poll_all_clients(clients, deadline)
            with service._lock:
                cache = service._dl_monitor_cache = (time.monotonic(), polled, generation)
        finally:
            with service._lock:
                service._dl_monitor_refresh = False

    with service._lock:
        raw_queue = list(getattr(service, "queue", ()) or ())
        queue_rows = [asdict(item) if not isinstance(item, dict) else dict(item) for item in raw_queue]

    active_queue = [r for r in queue_rows if r.get("state") in _IN_FLIGHT_QUEUE_STATES]
    owners: dict[tuple[str, str], int] = {}
    for row in active_queue:
        cid = str(row.get("download_client") or "")
        if ident := active_torrent_queue_hash(row, cid):
            owners[(cid, ident)] = owners.get((cid, ident), 0) + 1
    titles = Counter((str(r.get("download_client") or ""), str(r.get("release") or "")) for r in active_queue)

    claimed_queue_idx: set[int] = set()
    client_rollups: dict[str, dict[str, Any]] = {}
    client_order: list[str] = []
    downloads: list[dict[str, Any]] = []

    for meta, entries in cache[1]:
        cid = meta["id"]
        client_order.append(cid)
        client_rollups[cid] = {
            **meta,
            "active_count": 0,
            "downloading_count": 0,
            "completed_count": 0,
            "error_count": 0,
            "total_speed": 0,
            "overall_progress": None,
            "_entries": [],
        }
        for entry in entries:
            qrow = _match_queue_row(cid, entry, active_queue, owners, titles, claimed_queue_idx)
            state = entry["state"]
            if qrow and qrow.get("state") == "importing":
                state = "importing"
            # Skip already-imported/seeding entries not owned by an active queue row
            # unless they are actively downloading, queued, paused, checking, unpacking, or errored.
            if qrow is None and state == "completed":
                continue
            item = {
                "id": f"{cid}:{entry['key']}",
                "client_id": cid,
                "client_name": meta["name"],
                "client_type": meta["type"],
                "protocol": meta["protocol"],
                "name": entry["name"] or (str(qrow.get("release") or "") if qrow else "") or entry["key"],
                "game": str(qrow.get("game") or "") if qrow else "",
                "platform": str(qrow.get("platform") or "") if qrow else "",
                "queue_id": str(qrow.get("id") or "") if qrow else "",
                "queue_state": str(qrow.get("state") or "") if qrow else "",
                "progress": entry["progress"],
                "speed": entry["speed"],
                "eta": entry["eta"],
                "size": entry["size"],
                "downloaded": entry["downloaded"],
                "state": state,
                "detail": entry["detail"] or (
                    _without_url_secrets(str(qrow.get("detail") or ""))[:300] if qrow else ""
                ),
                "managed": qrow is not None,
            }
            downloads.append(item)
            client_rollups[cid]["_entries"].append(item)

    # Surface any remaining in-flight ROMarr queue rows whose client did not return live telemetry
    # (for example Blackhole, newly grabbed torrents before metadata arrives, or unreachable clients).
    for idx, qrow in enumerate(active_queue):
        if idx in claimed_queue_idx:
            continue
        qid = str(qrow.get("id") or "")
        cid = str(qrow.get("download_client") or "")
        rollup = client_rollups.get(cid)
        qstate = str(qrow.get("state") or "queued")
        mapped_state = "importing" if qstate == "importing" else ("queued" if qstate in ("grabbed", "queued") else "downloading")
        item = {
            "id": f"queue:{qid or qrow.get('release') or qrow.get('game')}",
            "client_id": cid,
            "client_name": rollup["name"] if rollup else (cid or "Download client"),
            "client_type": rollup["type"] if rollup else "",
            "protocol": rollup["protocol"] if rollup else "",
            "name": str(qrow.get("release") or qrow.get("game") or ""),
            "game": str(qrow.get("game") or ""),
            "platform": str(qrow.get("platform") or ""),
            "queue_id": qid,
            "queue_state": qstate,
            "progress": None,
            "speed": 0,
            "eta": None,
            "size": None,
            "downloaded": None,
            "state": mapped_state,
            "detail": _without_url_secrets(str(qrow.get("detail") or ""))[:300],
            "managed": True,
        }
        downloads.append(item)
        if rollup is not None:
            rollup["_entries"].append(item)

    # Compute per-client rollups before filtering downloads so client pills stay complete.
    client_list: list[dict[str, Any]] = []
    for cid in client_order:
        r = client_rollups[cid]
        entries = r.pop("_entries")
        active_entries = [e for e in entries if e["state"] in _ACTIVE_STATES]
        r["active_count"] = len(active_entries)
        r["downloading_count"] = sum(1 for e in entries if e["state"] == "downloading")
        r["completed_count"] = sum(1 for e in entries if e["state"] == "completed")
        r["error_count"] = sum(1 for e in entries if e["state"] == "error")
        r["total_speed"] = sum(e["speed"] for e in entries if e["state"] in _ACTIVE_STATES)
        r["overall_progress"] = _overall_progress(active_entries) if active_entries else None
        client_list.append(r)

    filt = str(client_filter or "").strip()
    visible = [d for d in downloads if d["client_id"] == filt] if filt else downloads
    visible.sort(key=lambda d: (
        _STATE_SORT_RANK.get(d["state"], 99),
        -(d["speed"] or 0),
        -(d["progress"] if d["progress"] is not None else -1.0),
        (d["game"] or d["name"]).lower(),
    ))

    active_all = [d for d in downloads if d["state"] in _ACTIVE_STATES]
    state_counts = Counter(d["state"] for d in downloads)
    summary = {
        "active_count": len(active_all),
        "downloading_count": state_counts["downloading"],
        "stalled_count": state_counts["stalled"],
        "queued_count": state_counts["queued"],
        "paused_count": state_counts["paused"],
        "checking_count": state_counts["checking"],
        "unpacking_count": state_counts["unpacking"],
        "importing_count": state_counts["importing"],
        "completed_count": state_counts["completed"],
        "error_count": state_counts["error"],
        "total_count": len(downloads),
        "total_speed": sum(d["speed"] for d in active_all),
        "total_speed_bps": sum(d["speed"] for d in active_all),
        "overall_progress": _overall_progress(active_all) if active_all else None,
        "clients_total": len(client_list),
        "clients_configured": sum(1 for c in client_list if c["configured"]),
        "clients_online": sum(1 for c in client_list if c["ok"]),
        "clients_active": sum(1 for c in client_list if c["active_count"] > 0),
    }

    return {
        "enabled": True,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": summary,
        "clients": client_list,
        "downloads": visible,
    }
