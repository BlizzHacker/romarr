"""Play-status backlog tracker, Backlog Roulette, and zero-key PC intelligence.

Stores per-game play status (`unplayed`, `wanted`, `owned`, `playing`,
`completed`, `shelved`), optional 1-10 personal rating, and notes in a
lightweight SQLite table under the ROMarr state directory, or in the database
when there is one (backlog_tables.py). Also powers
Backlog Roulette (random next-game picker filtered by platform/genre/status)
and zero-key ProtonDB / PCGamingWiki links for PC titles.
"""

from __future__ import annotations

import datetime as dt
import random
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import quote_plus

from .backlog_tables import BACKLOG, backlog_file, game_column, played_keys
from .moved_sqlite import SqliteTables
from .platforms import resolve as resolve_platform


def _canon_platform(platform: str) -> str:
    clean = str(platform or "").strip().lower()
    if not clean:
        return ""
    found = resolve_platform(clean)
    return found.slug if found is not None else clean

VALID_STATUSES: tuple[str, ...] = (
    "unplayed",
    "wanted",
    "owned",
    "playing",
    "completed",
    "shelved",
)

PC_PLATFORMS: frozenset[str] = frozenset({
    "pc", "win", "windows", "dos", "ms-dos", "linux", "mac", "macos", "steam",
})

STEAM_DECK_CATEGORIES: dict[int, str] = {
    0: "unknown",
    1: "unsupported",
    2: "playable",
    3: "verified",
}

PROTONDB_TIERS: frozenset[str] = frozenset({
    "native", "platinum", "gold", "silver", "bronze", "borked", "pending",
})

_PC_COMPAT_TTL_S = 6 * 3600.0
_PC_COMPAT_MAX_CACHE = 512
_PC_COMPAT_LOCK = threading.Lock()
_PC_COMPAT_CACHE: OrderedDict[tuple[str, str], tuple[float, dict]] = OrderedDict()
_NORM_TITLE_RE = re.compile(r"[^a-z0-9]+")
_PROTONDB_API = "https://www.protondb.com/api/v1/reports/summaries/{appid}.json"
_STEAM_DECK_API = "https://store.steampowered.com/saleaction/ajaxgetdeckappcompatibilityreport"
_STEAM_SEARCH_API = "https://store.steampowered.com/api/storesearch/"
_COMPAT_HEADERS = {"User-Agent": "ROMarr/1.31 (+https://github.com/BlizzHacker/romarr)", "Accept": "application/json"}


@dataclass(frozen=True)
class BacklogEntry:
    game_key: str
    title: str
    platform: str = ""
    status: str = "unplayed"
    rating: int = 0
    notes: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "game_key": self.game_key,
            "title": self.title,
            "platform": self.platform,
            "status": self.status,
            "rating": self.rating,
            "notes": self.notes,
            "updated_at": self.updated_at,
        }


def pc_intel_links(title: str, *, platform: str = "", steam_appid: str = "") -> dict:
    """Return zero-key ProtonDB and PCGamingWiki links for a title."""
    clean_title = str(title or "").strip()
    clean_app = str(steam_appid or "").strip()
    is_pc = (str(platform or "").strip().lower() in PC_PLATFORMS) or bool(clean_app)
    q = quote_plus(clean_title) if clean_title else ""
    pcgw = (
        f"https://www.pcgamingwiki.com/w/index.php?search={q}"
        if q else "https://www.pcgamingwiki.com/"
    )
    if clean_app and clean_app.isdigit():
        protondb = f"https://www.protondb.com/app/{clean_app}"
    elif q:
        protondb = f"https://www.protondb.com/search?q={q}"
    else:
        protondb = "https://www.protondb.com/"
    return {
        "title": clean_title,
        "platform": str(platform or "").strip().lower(),
        "is_pc": is_pc,
        "steam_appid": clean_app if clean_app.isdigit() else "",
        "pcgamingwiki_url": pcgw,
        "protondb_url": protondb,
    }


def _norm_title(text: str) -> str:
    return _NORM_TITLE_RE.sub(" ", str(text or "").lower()).strip()


def _resolve_steam_appid(title: str, http, *, timeout: float = 5.0) -> str:
    """Resolve a Steam AppID for a PC title via Steam's keyless storesearch API."""
    clean = str(title or "").strip()
    if not clean:
        return ""
    try:
        resp = http.get(
            _STEAM_SEARCH_API,
            params={"term": clean, "l": "english", "cc": "US"},
            headers=_COMPAT_HEADERS,
            timeout=timeout,
            allow_redirects=False,
        )
        if getattr(resp, "status_code", 0) != 200:
            return ""
        items = (resp.json() or {}).get("items") or []
    except Exception:
        return ""
    wanted = _norm_title(clean)
    if not wanted:
        return ""
    for item in items:
        if not isinstance(item, Mapping):
            continue
        appid = str(item.get("id") or "").strip()
        if not appid.isdigit():
            continue
        cand = _norm_title(str(item.get("name") or ""))
        if cand == wanted:
            return appid
    return ""


def clear_pc_compat_cache() -> None:
    """Clear the bounded in-memory ProtonDB/Steam Deck cache (for tests)."""
    with _PC_COMPAT_LOCK:
        _PC_COMPAT_CACHE.clear()


def fetch_pc_compatibility(
    title: str,
    *,
    platform: str = "",
    steam_appid: str = "",
    session=None,
    timeout: float = 5.0,
    use_cache: bool = True,
) -> dict:
    """Fetch zero-key ProtonDB tier and Steam Deck Verified status for a PC game.

    Always fails soft (returns the static `pc_intel_links` payload with unknown
    compatibility fields) if upstream services are unreachable or the title is
    not a PC release.
    """
    base = pc_intel_links(title, platform=platform, steam_appid=steam_appid)
    empty = {
        **base,
        "resolved_appid": base["steam_appid"],
        "protondb_tier": "",
        "protondb_confidence": "",
        "protondb_reports": 0,
        "steam_deck_category": 0,
        "steam_deck_status": "unknown",
        "linux_playable": False,
        "cached": False,
    }
    if not base["is_pc"] or (not base["title"] and not base["steam_appid"]):
        return empty

    cache_key = (_norm_title(base["title"]), base["steam_appid"])
    now = time.monotonic()
    if use_cache:
        with _PC_COMPAT_LOCK:
            hit = _PC_COMPAT_CACHE.get(cache_key)
            if hit is not None and (now - hit[0]) < _PC_COMPAT_TTL_S:
                _PC_COMPAT_CACHE.move_to_end(cache_key)
                return {**hit[1], "cached": True}

    owned_session = None
    http = session
    if http is None:
        import requests
        owned_session = requests.Session()
        owned_session.trust_env = False
        http = owned_session

    try:
        appid = base["steam_appid"] or _resolve_steam_appid(base["title"], http, timeout=timeout)
        result = dict(empty)
        if not appid or not appid.isdigit():
            return result

        result["resolved_appid"] = appid
        result["steam_appid"] = appid
        result["protondb_url"] = f"https://www.protondb.com/app/{appid}"

        proton_ok = False
        try:
            p_resp = http.get(
                _PROTONDB_API.format(appid=appid),
                headers=_COMPAT_HEADERS,
                timeout=timeout,
                allow_redirects=False,
            )
            p_status = getattr(p_resp, "status_code", 0)
            if p_status == 200:
                pdata = p_resp.json() or {}
                tier = str(pdata.get("tier") or pdata.get("bestReportedTier") or "").strip().lower()
                if tier in PROTONDB_TIERS:
                    result["protondb_tier"] = tier
                conf = str(pdata.get("confidence") or "").strip().lower()
                if conf:
                    result["protondb_confidence"] = conf[:32]
                total = pdata.get("total")
                if isinstance(total, int) and total >= 0:
                    result["protondb_reports"] = total
                proton_ok = True
            elif p_status == 404:
                # 404 means ProtonDB genuinely has no reports for this AppID yet.
                proton_ok = True
        except Exception:
            pass

        deck_ok = False
        try:
            d_resp = http.get(
                _STEAM_DECK_API,
                params={"nAppID": appid},
                headers=_COMPAT_HEADERS,
                timeout=timeout,
                allow_redirects=False,
            )
            if getattr(d_resp, "status_code", 0) == 200:
                ddata = d_resp.json() or {}
                results = ddata.get("results") if isinstance(ddata, Mapping) else None
                cat = results.get("resolved_category") if isinstance(results, Mapping) else None
                if isinstance(cat, int) and cat in STEAM_DECK_CATEGORIES:
                    result["steam_deck_category"] = cat
                    result["steam_deck_status"] = STEAM_DECK_CATEGORIES[cat]
                    deck_ok = True
                elif isinstance(ddata, Mapping) and ddata.get("success") == 1:
                    deck_ok = True
        except Exception:
            pass

        result["linux_playable"] = (
            result["steam_deck_status"] in ("verified", "playable")
            or result["protondb_tier"] in ("native", "platinum", "gold", "silver")
        )
        # Only cache when both upstream lookups answered cleanly (never pin transient failures for 6h).
        if use_cache and proton_ok and deck_ok:
            with _PC_COMPAT_LOCK:
                _PC_COMPAT_CACHE[cache_key] = (now, dict(result))
                _PC_COMPAT_CACHE.move_to_end(cache_key)
                while len(_PC_COMPAT_CACHE) > _PC_COMPAT_MAX_CACHE:
                    _PC_COMPAT_CACHE.popitem(last=False)
        return result
    finally:
        if owned_session is not None:
            owned_session.close()


def normalize_key(game_key: str = "", *, title: str = "", platform: str = "") -> str:
    raw = str(game_key or "").strip()
    if raw:
        return raw[:240]
    t = str(title or "").strip().lower()
    p = str(platform or "").strip().lower()
    if not t:
        return ""
    return f"{p}:{t}"[:240] if p else t[:240]


class BacklogStore:
    """Thread-safe store for game play status and Backlog Roulette.

    In the SQLite file `db_path`, or in `tables` when there is a database.
    """

    def __init__(self, db_path: Path, tables: SqliteTables | None = None):
        self.db_path = Path(db_path)
        self._tables = tables or backlog_file(self.db_path)

    def upsert(
        self,
        *,
        game_key: str = "",
        title: str | None = None,
        platform: str | None = None,
        status: str = "unplayed",
        rating: int | None = None,
        notes: str | None = None,
    ) -> BacklogEntry:
        clean_status = str(status or "unplayed").strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError(
                f"invalid status {status!r}; expected one of {', '.join(VALID_STATUSES)}"
            )
        has_title = title is not None and bool(str(title).strip())
        clean_title = str(title).strip()[:300] if has_title else ""
        has_platform = platform is not None and bool(str(platform).strip())
        clean_platform = str(platform).strip().lower()[:64] if has_platform else ""
        key = normalize_key(game_key, title=clean_title, platform=clean_platform)
        if not key:
            raise ValueError("game_key or title is required")
        has_rating = rating is not None
        clean_rating = 0
        if has_rating:
            if isinstance(rating, bool) or not isinstance(rating, int) or not (0 <= rating <= 10):
                raise ValueError("rating must be an integer between 0 and 10")
            clean_rating = rating
        has_notes = notes is not None
        clean_notes = str(notes).strip()[:2000] if has_notes else ""
        now = time.time()

        def save(rows) -> dict:
            old = rows.get(BACKLOG, key) or {"title": key, "platform": "", "rating": 0, "notes": ""}
            prev_status = str(old.get("status") or "")
            prev_ts = float(old.get("updated_at") or 0.0)
            # Keep the original completion timestamp when editing notes/ratings on
            # an already-completed entry so monthly completion charts stay accurate.
            effective_ts = prev_ts if (clean_status == "completed" and prev_status == "completed" and prev_ts > 0) else now
            row = {
                **old,
                "game_key": key,
                "title": clean_title if has_title else str(old["title"]),
                "platform": clean_platform if has_platform else str(old["platform"]),
                "status": clean_status,
                "rating": clean_rating if has_rating else int(old["rating"]),
                "notes": clean_notes if has_notes else str(old["notes"]),
                "updated_at": effective_ts,
            }
            rows.put(BACKLOG, row)
            return row
        return self._row_to_entry(self._tables.run(save))

    @staticmethod
    def _row_to_entry(row: Mapping) -> BacklogEntry:
        return BacklogEntry(
            game_key=str(row["game_key"]),
            title=str(row["title"]),
            platform=str(row["platform"]),
            status=str(row["status"]),
            rating=int(row["rating"]),
            notes=str(row["notes"]),
            updated_at=float(row["updated_at"]),
        )

    def list_entries(
        self,
        *,
        status: str = "",
        platform: str = "",
        q: str = "",
        limit: int = 500,
        never_played: bool = False,
    ) -> dict:
        clean_status = status.strip().lower() if status else ""
        if clean_status and clean_status not in VALID_STATUSES:
            raise ValueError(f"invalid status {status!r}")
        clean_platform = platform.strip().lower() if platform else ""
        clean_q = q.strip().lower() if q else ""
        lim = max(1, min(2000, int(limit)))
        in_file = self._tables.database is None
        where, values = [], []
        if clean_status:
            where.append('"status" = ?')
            values.append(clean_status)
        if clean_platform:
            where.append('LOWER("platform") = ?')
            values.append(clean_platform)
        if clean_q:
            # Without ESCAPE, a backslash means itself on SQLite only.
            where.append(f"""{'LOWER("title")' if in_file else '"title_lower"'} LIKE ? ESCAPE '|'""")
            values.append("%" + clean_q.replace("|", "||") + "%")
        if not in_file:     # PostgreSQL refuses a NUL, and no column has one
            values = [value.replace("\0", "") for value in values]
        tail = 'ORDER BY "updated_at" DESC'

        def look(rows):
            found = rows.find(BACKLOG, " AND ".join(where), values,
                              tail if never_played else f"{tail} LIMIT {lim}")
            if never_played:
                # A session goes by the game's title and platform, the entry
                # often by the library's id.
                played = played_keys(rows, game_column(self._tables))
                found = [row for row in found if played.isdisjoint((row["game_key"], normalize_key(
                    title=row["title"], platform=row["platform"])))][:lim]
            return found, rows.select(BACKLOG, '"status", COUNT(*)', tail='GROUP BY "status"')

        found, by_status = self._tables.query(look)
        counts = {s: 0 for s in VALID_STATUSES}
        for name, count in by_status:
            if name in counts:
                counts[name] = int(count)
        return {
            "items": [self._row_to_entry(r).to_dict() for r in found],
            "counts": counts,
            "statuses": list(VALID_STATUSES),
        }

    def status_map(self) -> dict[str, BacklogEntry]:
        rows = self._tables.query(lambda rows: rows.find(BACKLOG))
        return {str(r["game_key"]): self._row_to_entry(r) for r in rows}

    def spin_roulette(
        self,
        library_games: Iterable[Mapping[str, object]],
        *,
        platform: str = "",
        genre: str = "",
        status: str = "",
        rng: random.Random | None = None,
        played_keys: set[str] | None = None,
    ) -> dict:
        """Pick one random game matching the filters (defaults to excluding completed/shelved)."""
        plat_filter = platform.strip().lower()
        genre_filter = genre.strip().lower()
        status_filter = status.strip().lower()
        if status_filter and status_filter not in VALID_STATUSES:
            raise ValueError(f"invalid status {status!r}")

        statuses = self.status_map()
        candidates: list[dict] = []
        seen: set[str] = set()

        for g in library_games:
            title = str(g.get("name") or g.get("title") or "").strip()
            plat = str(g.get("platform") or "").strip().lower()
            gid = str(g.get("id") or "")
            key = normalize_key(gid, title=title, platform=plat) or normalize_key(title=title, platform=plat)
            if not title or not key or key in seen:
                continue
            seen.add(key)

            entry = statuses.get(key) or statuses.get(normalize_key(title=title, platform=plat))
            if entry is not None:
                seen.add(entry.game_key)
            if played_keys and (key in played_keys or normalize_key(title=title, platform=plat) in played_keys):
                continue
            cur_status = entry.status if entry else "unplayed"
            if status_filter:
                if cur_status != status_filter:
                    continue
            elif cur_status in ("completed", "shelved"):
                continue

            if plat_filter and plat != plat_filter:
                continue
            genres_raw = g.get("genres") or ()
            genres = [str(x).strip() for x in genres_raw if str(x).strip()]
            if genre_filter and not any(genre_filter in gx.lower() for gx in genres):
                continue

            candidates.append({
                "id": gid,
                "game_key": key,
                "title": title,
                "platform": plat,
                "cover": str(g.get("cover") or ""),
                "year": int(g.get("year") or 0),
                "genres": genres,
                "status": cur_status,
                "rating": entry.rating if entry else 0,
                "notes": entry.notes if entry else "",
                "pc_intel": pc_intel_links(title, platform=plat),
            })

        # Also include tracked backlog entries when library_games is empty or filtered to wanted
        for entry in statuses.values():
            if entry.game_key in seen:
                continue
            if played_keys and (entry.game_key in played_keys or
                                normalize_key(title=entry.title, platform=entry.platform) in played_keys):
                continue
            if status_filter:
                if entry.status != status_filter:
                    continue
            elif entry.status in ("completed", "shelved"):
                continue
            if plat_filter and entry.platform != plat_filter:
                continue
            if genre_filter:
                continue
            seen.add(entry.game_key)
            candidates.append({
                "id": "",
                "game_key": entry.game_key,
                "title": entry.title,
                "platform": entry.platform,
                "cover": "",
                "year": 0,
                "genres": [],
                "status": entry.status,
                "rating": entry.rating,
                "notes": entry.notes,
                "pc_intel": pc_intel_links(entry.title, platform=entry.platform),
            })

        if not candidates:
            return {"ok": True, "pick": None, "candidates_count": 0}
        chooser = rng or random
        return {
            "ok": True,
            "pick": chooser.choice(candidates),
            "candidates_count": len(candidates),
        }

    def insights(
        self,
        library_games: Iterable[Mapping[str, object]] = (),
        *,
        journal_entries: Iterable[Mapping[str, object]] = (),
        journal_daily: Iterable[Mapping[str, object]] | None = None,
        game_meta: Iterable[Mapping[str, object]] = (),
        today: dt.date | None = None,
        limit_recommended: int = 6,
    ) -> dict:
        """Backlog burn-down stats, play-time streaks, and explainable next picks."""
        ref_day = today or dt.date.today()
        statuses = dict(self.status_map())

        # Reconcile normal Game Editor metadata (`settings.game_meta`) with BACKLOG rows.
        # Build canonical normalized lookup by (canonical_platform, title) to avoid double-counting
        # and ensure display names like "PC (Windows)" match canonical slugs like "win".
        by_pt: dict[str, BacklogEntry] = {}
        for entry in statuses.values():
            pt = normalize_key(title=entry.title, platform=_canon_platform(entry.platform))
            if pt:
                by_pt[pt] = entry

        for raw_meta in game_meta:
            if not isinstance(raw_meta, Mapping):
                continue
            m_title = str(raw_meta.get("game") or "").strip()
            m_plat = _canon_platform(str(raw_meta.get("platform") or ""))
            m_status = str(raw_meta.get("status") or "").strip().lower()
            m_rating_raw = raw_meta.get("rating") or 0
            try:
                m_rating = int(m_rating_raw)
            except (TypeError, ValueError):
                m_rating = 0
            if not m_title or (m_status not in VALID_STATUSES and not (1 <= m_rating <= 10)):
                continue
            pt = normalize_key(title=m_title, platform=m_plat)
            if not pt:
                continue
            existing = by_pt.get(pt)
            if existing is not None:
                merged_status = existing.status if existing.status != "unplayed" else (m_status if m_status in VALID_STATUSES else existing.status)
                merged_rating = existing.rating if existing.rating > 0 else (m_rating if 1 <= m_rating <= 10 else 0)
                if merged_status != existing.status or merged_rating != existing.rating:
                    merged = BacklogEntry(
                        game_key=existing.game_key,
                        title=existing.title,
                        platform=existing.platform,
                        status=merged_status,
                        rating=merged_rating,
                        notes=existing.notes,
                        updated_at=existing.updated_at,
                    )
                    statuses[existing.game_key] = merged
                    by_pt[pt] = merged
            else:
                synth = BacklogEntry(
                    game_key=pt,
                    title=m_title,
                    platform=m_plat,
                    status=m_status if m_status in VALID_STATUSES else "owned",
                    rating=m_rating if 1 <= m_rating <= 10 else 0,
                    notes=str(raw_meta.get("notes") or ""),
                    updated_at=0.0,
                )
                statuses[pt] = synth
                by_pt[pt] = synth

        counts = {s: 0 for s in VALID_STATUSES}
        rated_sum = 0
        rated_count = 0

        # Build recent 6 calendar months (oldest -> newest) for burn-down chart.
        months: list[str] = []
        y, m = ref_day.year, ref_day.month
        for _ in range(6):
            months.append(f"{y:04d}-{m:02d}")
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        months.reverse()
        burndown_map = {ym: {"month": ym, "completed": 0, "seconds": 0} for ym in months}

        fav_platforms: dict[str, float] = {}
        for entry in statuses.values():
            if entry.status in counts:
                counts[entry.status] += 1
            if entry.rating > 0:
                rated_sum += entry.rating
                rated_count += 1
            if entry.status == "completed" and entry.updated_at > 0:
                try:
                    ym = dt.datetime.fromtimestamp(entry.updated_at, tz=dt.timezone.utc).strftime("%Y-%m")
                    if ym in burndown_map:
                        burndown_map[ym]["completed"] += 1
                except (OSError, OverflowError, ValueError):
                    pass
            if entry.platform and (entry.rating >= 7 or entry.status in ("completed", "playing")):
                cplat = _canon_platform(entry.platform)
                weight = float(entry.rating) / 5.0 if entry.rating >= 7 else 1.0
                fav_platforms[cplat] = fav_platforms.get(cplat, 0.0) + weight

        tracked_total = sum(counts.values())
        completion_pct = round((counts["completed"] / tracked_total) * 100.0, 1) if tracked_total else 0.0
        average_rating = round(rated_sum / rated_count, 1) if rated_count else 0.0

        # Journal activity windows, monthly playtime (summed in seconds first), and timed-play streak.
        day_7 = ref_day - dt.timedelta(days=6)
        day_30 = ref_day - dt.timedelta(days=29)
        sessions_7d = 0
        seconds_7d = 0
        sessions_30d = 0
        seconds_30d = 0
        total_seconds = 0
        active_days: set[dt.date] = set()

        if journal_daily is not None:
            for row in journal_daily:
                dur_s = max(0, int(row.get("seconds") or 0))
                sess_cnt = max(0, int(row.get("sessions") or 0))
                timed_cnt = max(0, int(row.get("timed_sessions") or (1 if dur_s > 0 else 0)))
                total_seconds += dur_s
                raw_day = str(row.get("played_on") or "").strip()
                try:
                    played_day = dt.date.fromisoformat(raw_day)
                except ValueError:
                    continue
                if dur_s > 0 or timed_cnt > 0:
                    active_days.add(played_day)
                if day_7 <= played_day <= ref_day:
                    sessions_7d += sess_cnt
                    seconds_7d += dur_s
                if day_30 <= played_day <= ref_day:
                    sessions_30d += sess_cnt
                    seconds_30d += dur_s
                ym = raw_day[:7]
                if ym in burndown_map:
                    burndown_map[ym]["seconds"] += dur_s
        else:
            for row in journal_entries:
                secs = int(row.get("seconds") or 0)
                mins = int(row.get("minutes") or 0)
                dur_s = secs if secs > 0 else max(0, mins) * 60
                total_seconds += dur_s
                raw_day = str(row.get("played_on") or "").strip()
                try:
                    played_day = dt.date.fromisoformat(raw_day)
                except ValueError:
                    continue
                if dur_s > 0:
                    active_days.add(played_day)
                if day_7 <= played_day <= ref_day:
                    sessions_7d += 1
                    seconds_7d += dur_s
                if day_30 <= played_day <= ref_day:
                    sessions_30d += 1
                    seconds_30d += dur_s
                ym = raw_day[:7]
                if ym in burndown_map:
                    burndown_map[ym]["seconds"] += dur_s

        streak_days = 0
        cursor = ref_day if ref_day in active_days else (ref_day - dt.timedelta(days=1))
        while cursor in active_days:
            streak_days += 1
            cursor -= dt.timedelta(days=1)

        shelf_list = list(library_games)
        id_counts: dict[str, int] = {}
        for g in shelf_list:
            gid_k = str(g.get("id") or "").strip()
            if gid_k:
                id_counts[gid_k] = id_counts.get(gid_k, 0) + 1

        def _resolve_status_entry(gid: str, title: str, plat: str) -> BacklogEntry | None:
            cplat = _canon_platform(plat)
            pt = normalize_key(title=title, platform=cplat)
            raw_pt = normalize_key(title=title, platform=plat)
            key = normalize_key(gid, title=title, platform=plat)
            by_id = statuses.get(key)
            if by_id is not None:
                is_id_placeholder = (by_id.title == by_id.game_key and not by_id.platform)
                if is_id_placeholder:
                    if gid and id_counts.get(gid, 0) == 1:
                        meta_match = statuses.get(pt) or statuses.get(raw_pt) or by_pt.get(pt)
                        if meta_match is not None and (by_id.status == "unplayed" or by_id.rating == 0):
                            return BacklogEntry(
                                game_key=by_id.game_key,
                                title=meta_match.title or title,
                                platform=meta_match.platform or cplat,
                                status=meta_match.status if by_id.status == "unplayed" else by_id.status,
                                rating=by_id.rating if by_id.rating > 0 else meta_match.rating,
                                notes=by_id.notes or meta_match.notes,
                                updated_at=by_id.updated_at or meta_match.updated_at,
                            )
                        return by_id
                else:
                    entry_pt = normalize_key(title=by_id.title, platform=_canon_platform(by_id.platform))
                    if not entry_pt or entry_pt == pt:
                        return by_id
            return statuses.get(pt) or statuses.get(raw_pt) or by_pt.get(pt)

        # Infer favorite genres from rated/completed/playing games present in library.
        fav_genres: dict[str, float] = {}
        for g in shelf_list:
            title = str(g.get("name") or g.get("title") or "").strip()
            plat = str(g.get("platform") or "").strip().lower()
            gid = str(g.get("id") or "")
            entry = _resolve_status_entry(gid, title, plat)
            if entry is not None and (entry.rating >= 7 or entry.status in ("completed", "playing")):
                weight = float(entry.rating) / 5.0 if entry.rating >= 7 else 1.0
                for gx in (g.get("genres") or ()):
                    gl = str(gx).strip().lower()
                    if gl:
                        fav_genres[gl] = fav_genres.get(gl, 0.0) + weight

        # Score unplayed/owned library titles deterministically with human-readable reasons.
        scored: list[tuple[float, str, dict]] = []
        seen: set[tuple[str, str, str]] = set()
        for g in shelf_list:
            title = str(g.get("name") or g.get("title") or "").strip()
            plat = str(g.get("platform") or "").strip().lower()
            cplat = _canon_platform(plat)
            gid = str(g.get("id") or "")
            src = str(g.get("source") or "")
            lib_id = str(g.get("library_id") or "")
            key = normalize_key(gid, title=title, platform=plat)
            pt = normalize_key(title=title, platform=cplat)
            dedupe_key = (lib_id or src, cplat, gid or pt)
            if not title or not key or dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            entry = _resolve_status_entry(gid, title, plat)
            status = entry.status if entry else "unplayed"
            if status in ("completed", "shelved", "playing"):
                continue

            genres = [str(x).strip() for x in (g.get("genres") or ()) if str(x).strip()]
            score = 0.0
            reasons: list[str] = []
            best_genre = ""
            best_genre_w = 0.0
            for gx in genres:
                w = fav_genres.get(gx.lower(), 0.0)
                if w > best_genre_w:
                    best_genre_w = w
                    best_genre = gx
            if best_genre_w > 0:
                score += best_genre_w * 3.0
                reasons.append(f"Matches your favorite genre ({best_genre})")
            plat_w = fav_platforms.get(cplat, 0.0)
            if plat_w > 0:
                score += plat_w * 1.5
                reasons.append(f"Matches a platform you enjoy ({plat})")
            if status == "owned":
                score += 1.0
                reasons.append("Marked owned in your backlog")
            elif status == "wanted":
                score += 0.5
            if g.get("cover"):
                score += 0.2
            if not reasons:
                reasons.append("Unplayed in your library")

            scored.append((
                score,
                title.lower(),
                {
                    "id": gid,
                    "source": src,
                    "library_id": lib_id,
                    "game_key": key,
                    "title": title,
                    "platform": plat,
                    "cover": str(g.get("cover") or ""),
                    "year": int(g.get("year") or 0),
                    "genres": genres[:3],
                    "status": status,
                    "score": round(score, 2),
                    "reason": reasons[0],
                    "pc_intel": pc_intel_links(title, platform=plat),
                },
            ))

        scored.sort(key=lambda item: (-item[0], item[1]))
        lim = max(1, min(int(limit_recommended), 24))
        recommended_next = [item[2] for item in scored[:lim]]

        monthly_burndown = [
            {
                "month": burndown_map[ym]["month"],
                "completed": burndown_map[ym]["completed"],
                "minutes": burndown_map[ym]["seconds"] // 60,
            }
            for ym in months
        ]

        return {
            "ok": True,
            "counts": counts,
            "tracked_total": tracked_total,
            "completed_total": counts["completed"],
            "completion_pct": completion_pct,
            "average_rating": average_rating,
            "rated_count": rated_count,
            "sessions_7d": sessions_7d,
            "minutes_7d": seconds_7d // 60,
            "sessions_30d": sessions_30d,
            "minutes_30d": seconds_30d // 60,
            "total_minutes": total_seconds // 60,
            "streak_days": streak_days,
            "monthly_burndown": monthly_burndown,
            "recommended_next": recommended_next,
        }
