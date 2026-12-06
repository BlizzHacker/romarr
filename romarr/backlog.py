"""Play-status backlog tracker, Backlog Roulette, and zero-key PC intelligence.

Stores per-game play status (`unplayed`, `wanted`, `owned`, `playing`,
`completed`, `shelved`), optional 1-10 personal rating, and notes in a
lightweight SQLite table under the ROMarr state directory. Also powers
Backlog Roulette (random next-game picker filtered by platform/genre/status)
and zero-key ProtonDB / PCGamingWiki links for PC titles.
"""

from __future__ import annotations

import random
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import quote_plus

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
    """Thread-safe SQLite store for game play status and Backlog Roulette."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS backlog (
                    game_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'unplayed',
                    rating INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            con.execute("CREATE INDEX IF NOT EXISTS idx_backlog_status ON backlog(status)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_backlog_platform ON backlog(platform)")

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def upsert(
        self,
        *,
        game_key: str = "",
        title: str = "",
        platform: str = "",
        status: str = "unplayed",
        rating: int | None = None,
        notes: str | None = None,
    ) -> BacklogEntry:
        clean_status = str(status or "unplayed").strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError(
                f"invalid status {status!r}; expected one of {', '.join(VALID_STATUSES)}"
            )
        clean_title = str(title or "").strip()[:300]
        clean_platform = str(platform or "").strip().lower()[:64]
        key = normalize_key(game_key, title=clean_title, platform=clean_platform)
        if not key:
            raise ValueError("game_key or title is required")
        if not clean_title:
            clean_title = key
        clean_rating = 0
        if rating is not None:
            try:
                clean_rating = max(0, min(10, int(rating)))
            except (TypeError, ValueError) as exc:
                raise ValueError("rating must be an integer between 0 and 10") from exc
        clean_notes = str(notes or "").strip()[:2000]
        now = time.time()
        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO backlog (game_key, title, platform, status, rating, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(game_key) DO UPDATE SET
                    title = excluded.title,
                    platform = CASE WHEN excluded.platform != '' THEN excluded.platform ELSE backlog.platform END,
                    status = excluded.status,
                    rating = excluded.rating,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (key, clean_title, clean_platform, clean_status, clean_rating, clean_notes, now),
            )
            row = con.execute("SELECT * FROM backlog WHERE game_key = ?", (key,)).fetchone()
        return self._row_to_entry(row)

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> BacklogEntry:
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
    ) -> dict:
        clauses: list[str] = []
        params: list[object] = []
        if status:
            clean_status = status.strip().lower()
            if clean_status not in VALID_STATUSES:
                raise ValueError(f"invalid status {status!r}")
            clauses.append("status = ?")
            params.append(clean_status)
        if platform:
            clauses.append("LOWER(platform) = ?")
            params.append(platform.strip().lower())
        if q:
            clauses.append("LOWER(title) LIKE ?")
            params.append(f"%{q.strip().lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(2000, int(limit)))
        with self._lock, self._connect() as con:
            rows = con.execute(
                f"SELECT * FROM backlog {where} ORDER BY updated_at DESC LIMIT ?",
                (*params, lim),
            ).fetchall()
            counts_rows = con.execute(
                "SELECT status, COUNT(*) AS n FROM backlog GROUP BY status"
            ).fetchall()
        counts = {s: 0 for s in VALID_STATUSES}
        for cr in counts_rows:
            st = str(cr["status"])
            if st in counts:
                counts[st] = int(cr["n"])
        return {
            "items": [self._row_to_entry(r).to_dict() for r in rows],
            "counts": counts,
            "statuses": list(VALID_STATUSES),
        }

    def status_map(self) -> dict[str, BacklogEntry]:
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT * FROM backlog").fetchall()
        return {str(r["game_key"]): self._row_to_entry(r) for r in rows}

    def spin_roulette(
        self,
        library_games: Iterable[Mapping[str, object]],
        *,
        platform: str = "",
        genre: str = "",
        status: str = "",
        rng: random.Random | None = None,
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
