"""Play journal and personal screenshot gallery per game.

Backlog statuses say where a game stands; the journal says what happened:
dated sessions with an optional length and a note ("beat the Water Temple,
2h"). Screenshots are the user's own uploads, kept beside the journal.

Both live next to the backlog in the state directory: journal rows in the
same SQLite file, or in the database when there is one (backlog_tables.py),
image files under ``screenshots/``. Images are accepted
only as PNG, JPEG, WebP or GIF, recognised by their first bytes rather than
by a name or a declared type, and are always served back with the type
those bytes prove.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import time
from collections.abc import Mapping
from pathlib import Path

from .backlog import normalize_key
from .backlog_tables import (
    GIVEN_IDS,
    JOURNAL,
    SCREENSHOTS,
    backlog_file,
    game_column,
    played_keys,
)
from .moved_sqlite import FileTable, Rows, SqliteTables
from .tables import key_for

MAX_NOTE = 2000
MAX_CAPTION = 200
MAX_MINUTES = 24 * 60
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_SCREENSHOTS_PER_GAME = 200

_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"GIF87a", "image/gif", "gif"),
    (b"GIF89a", "image/gif", "gif"),
)


def image_type(data: bytes) -> tuple[str, str] | None:
    """(content type, extension) proved by the bytes, or None."""
    for magic, ctype, ext in _SIGNATURES:
        if data.startswith(magic):
            return ctype, ext
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def _played_on(value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return dt.date.today().isoformat()
    try:
        day = dt.date.fromisoformat(raw)
    except ValueError:
        raise ValueError("played_on must be a date like 2026-12-07") from None
    if day > dt.date.today() + dt.timedelta(days=1):
        raise ValueError("played_on cannot be in the future")
    return day.isoformat()


def _minutes(value) -> int:
    if value in (None, ""):
        return 0
    if isinstance(value, bool):
        raise ValueError("minutes must be a whole number")
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValueError("minutes must be a whole number") from None
    if not 0 <= minutes <= MAX_MINUTES:
        raise ValueError(f"minutes must be between 0 and {MAX_MINUTES}")
    return minutes


class PlayJournal:
    """Thread-safe journal and screenshot store for one ROMarr instance.

    Its rows are in the SQLite file `db_path`, or in `tables` when there is a
    database.
    """

    def __init__(self, db_path: Path, shots_dir: Path, tables: SqliteTables | None = None):
        self.db_path = Path(db_path)
        self.shots_dir = Path(shots_dir)
        self._tables = tables or backlog_file(self.db_path)
        self._game = game_column(self._tables)

    @staticmethod
    def key(game_key: str = "", *, title: str = "", platform: str = "") -> str:
        key = normalize_key(game_key, title=str(title or "").strip(),
                            platform=str(platform or "").strip().lower())
        if not key:
            raise ValueError("game_key or title is required")
        return key

    def _of(self, game_key: str) -> tuple[str, tuple[str]]:
        """The condition for one game's rows, and its value."""
        key = game_key if self._tables.database is None else key_for(game_key)
        return f"{self._game} = ?", (key,)

    @staticmethod
    def _add(rows: Rows, of: FileTable, fields: dict) -> dict:
        row = {"id": rows.next_id(of, GIVEN_IDS), **fields}
        rows.add(of, row)
        return row

    # -- journal -------------------------------------------------------

    def add_entry(self, *, game_key: str = "", title: str = "", platform: str = "",
                  played_on=None, minutes=None, note: str = "") -> dict:
        key = self.key(game_key, title=title, platform=platform)
        clean_note = str(note or "").strip()[:MAX_NOTE]
        day = _played_on(played_on)
        length = _minutes(minutes)
        if not clean_note and not length:
            raise ValueError("Write a note or a play time")
        return self._add_session({
            "game_key": key, "title": str(title or "").strip()[:300],
            "platform": str(platform or "").strip().lower()[:64], "played_on": day,
            "minutes": length, "note": clean_note, "created_at": time.time(),
            "seconds": 0, "source": "manual"})

    def add_automatic(self, *, title: str, platform: str, played_on, seconds: int,
                      source: str) -> dict:
        if source not in {"native", "browser"} or not 1 <= seconds <= MAX_MINUTES * 60:
            raise ValueError("Invalid automatic play session")
        key = self.key(title=title, platform=platform)
        return self._add_session({
            "game_key": key, "title": title.strip()[:300], "platform": platform.lower()[:64],
            "played_on": _played_on(played_on), "minutes": seconds // 60, "note": "",
            "created_at": time.time(), "seconds": seconds, "source": source})

    def _add_session(self, fields: dict) -> dict:
        return self._entry(self._tables.run(lambda rows: self._add(rows, JOURNAL, fields)))

    @staticmethod
    def _entry(values: Mapping) -> dict:
        item = {"id": int(values["id"]), "game_key": values["game_key"], "played_on": values["played_on"],
                "minutes": int(values["minutes"]), "note": values["note"]}
        if values["source"] != "manual":
            item.update(seconds=int(values["seconds"]), source=values["source"])
        return item

    def entries(self, game_key: str, limit: int = 200) -> list[dict]:
        rows = self._tables.query(lambda rows: rows.find(
            JOURNAL, *self._of(game_key),
            f'ORDER BY "played_on" DESC, "id" DESC LIMIT {max(1, min(int(limit), 1000))}'))
        return [self._entry(r) for r in rows]

    def all_entries(self, limit: int = 2000) -> list[dict]:
        """Recent journal sessions across all games (newest first)."""
        lim = max(1, min(int(limit), 5000))
        rows = self._tables.query(lambda rows: rows.find(
            JOURNAL, "", (), f'ORDER BY "played_on" DESC, "id" DESC LIMIT {lim}'))
        return [self._entry(r) for r in rows]

    def daily_aggregates(self) -> list[dict]:
        """Complete per-day session and duration totals across the entire journal."""
        seconds = """SUM(CASE WHEN "source" = 'manual' THEN "minutes" * 60 ELSE "seconds" END)"""
        timed = """SUM(CASE WHEN "minutes" > 0 OR "seconds" > 0 THEN 1 ELSE 0 END)"""
        rows = self._tables.query(lambda rows: rows.select(
            JOURNAL,
            f'"played_on", COALESCE({seconds}, 0), COUNT(*), COALESCE({timed}, 0)',
            tail='GROUP BY "played_on" ORDER BY "played_on" DESC',
        ))
        return [
            {
                "played_on": str(r[0] or ""),
                "seconds": max(0, int(r[1] or 0)),
                "sessions": max(0, int(r[2] or 0)),
                "timed_sessions": max(0, int(r[3] or 0)),
            }
            for r in rows
        ]

    def summary(self, game_key: str = "") -> dict:
        """Second-precision totals across all entries, not just a page of results."""
        seconds = """SUM(CASE WHEN "source" = 'manual' THEN "minutes" * 60 ELSE "seconds" END)"""
        [row] = self._tables.query(lambda rows: rows.select(
            JOURNAL, f"COALESCE({seconds}, 0), COUNT(DISTINCT {self._game}), COUNT(*)",
            *(self._of(game_key) if game_key else ())))
        return {"seconds": int(row[0]), "games": int(row[1]), "sessions": int(row[2])}

    def played_keys(self) -> set[str]:
        return self._tables.query(lambda rows: played_keys(rows, self._game))

    def totals(self) -> dict:
        """Compatibility summary for the stats card and friend leaderboard."""
        summary = self.summary()
        return {"minutes": summary["seconds"] // 60, "games": summary["games"]}

    def delete_entry(self, entry_id) -> bool:
        row_id = int(entry_id)
        return self._tables.run(lambda rows: rows.drop(JOURNAL, row_id)) > 0

    # -- screenshots ---------------------------------------------------

    def add_screenshot(self, *, data: bytes, game_key: str = "", title: str = "",
                       platform: str = "", caption: str = "") -> dict:
        key = self.key(game_key, title=title, platform=platform)
        if not data:
            raise ValueError("The screenshot is empty")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError(f"Screenshots can be at most {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
        kind = image_type(data)
        if kind is None:
            raise ValueError("Screenshots must be PNG, JPEG, WebP or GIF images")
        ctype, ext = kind
        digest = hashlib.sha256(data).hexdigest()
        folder = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
        relative = f"{folder}/{digest[:32]}.{ext}"
        fields = {"game_key": key, "file": relative, "content_type": ctype, "size": len(data),
                  "caption": str(caption or "").strip()[:MAX_CAPTION], "created_at": time.time()}

        def store(rows) -> dict:
            if rows.count(SCREENSHOTS, *self._of(key)) >= MAX_SCREENSHOTS_PER_GAME:
                raise ValueError(f"At most {MAX_SCREENSHOTS_PER_GAME} screenshots per game")
            # Before the row, which must not name a file that is not there.
            # Writing it again changes nothing.
            target = self.shots_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)
            return self._add(rows, SCREENSHOTS, fields)
        return self._shot(self._tables.run(store))

    @staticmethod
    def _shot(row: Mapping) -> dict:
        return {"id": int(row["id"]), "game_key": row["game_key"], "caption": row["caption"],
                "size": int(row["size"]), "content_type": row["content_type"],
                "created_at": float(row["created_at"])}

    def screenshots(self, game_key: str) -> list[dict]:
        rows = self._tables.query(lambda rows: rows.find(
            SCREENSHOTS, *self._of(game_key), 'ORDER BY "id" DESC'))
        return [self._shot(r) for r in rows]

    def screenshot_file(self, shot_id) -> tuple[bytes, str] | None:
        """The image bytes and the type they prove, or None."""
        row_id = int(shot_id)
        row = self._tables.query(lambda rows: rows.get(SCREENSHOTS, row_id))
        if row is None:
            return None
        root = self.shots_dir.resolve()
        path = (self.shots_dir / str(row["file"])).resolve()
        if root not in path.parents or not path.is_file():
            return None
        data = path.read_bytes()
        kind = image_type(data)
        return (data, kind[0]) if kind else None

    def delete_screenshot(self, shot_id) -> bool:
        row_id = int(shot_id)

        def delete(rows) -> tuple[str, bool] | None:
            row = rows.get(SCREENSHOTS, row_id)
            if row is None:
                return None
            rows.drop(SCREENSHOTS, row_id)
            # The same image uploaded twice shares one file; keep it while
            # another row still points at it.
            return str(row["file"]), rows.count(SCREENSHOTS, '"file" = ?', (row["file"],)) > 0

        deleted = self._tables.run(delete)
        if deleted is None:
            return False
        file, still = deleted
        if not still:
            try:
                (self.shots_dir / file).unlink()
            except FileNotFoundError:
                pass
        return True
