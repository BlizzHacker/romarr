"""Play journal and personal screenshot gallery per game.

Backlog statuses say where a game stands; the journal says what happened:
dated sessions with an optional length and a note ("beat the Water Temple,
2h"). Screenshots are the user's own uploads, kept beside the journal.

Both live next to the backlog in the state directory: journal rows in the
same SQLite file, image files under ``screenshots/``. Images are accepted
only as PNG, JPEG, WebP or GIF, recognised by their first bytes rather than
by a name or a declared type, and are always served back with the type
those bytes prove.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .backlog import normalize_key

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
    """Thread-safe journal and screenshot store for one ROMarr instance."""

    def __init__(self, db_path: Path, shots_dir: Path):
        self.db_path = Path(db_path)
        self.shots_dir = Path(shots_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS play_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_key TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT '',
                    played_on TEXT NOT NULL,
                    minutes INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS play_screenshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_key TEXT NOT NULL,
                    file TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    caption TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            columns = {row[1] for row in con.execute("PRAGMA table_info(play_journal)")}
            if "seconds" not in columns:
                con.execute("ALTER TABLE play_journal ADD COLUMN seconds INTEGER NOT NULL DEFAULT 0")
            if "source" not in columns:
                con.execute("ALTER TABLE play_journal ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
            con.execute("CREATE INDEX IF NOT EXISTS idx_journal_game ON play_journal(game_key)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_shots_game ON play_screenshots(game_key)")

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(str(self.db_path), timeout=10)
        try:
            con.row_factory = sqlite3.Row
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def key(game_key: str = "", *, title: str = "", platform: str = "") -> str:
        key = normalize_key(game_key, title=str(title or "").strip(),
                            platform=str(platform or "").strip().lower())
        if not key:
            raise ValueError("game_key or title is required")
        return key

    # -- journal -------------------------------------------------------

    def add_entry(self, *, game_key: str = "", title: str = "", platform: str = "",
                  played_on=None, minutes=None, note: str = "") -> dict:
        key = self.key(game_key, title=title, platform=platform)
        clean_note = str(note or "").strip()[:MAX_NOTE]
        day = _played_on(played_on)
        length = _minutes(minutes)
        if not clean_note and not length:
            raise ValueError("Write a note or a play time")
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT INTO play_journal (game_key, title, platform, played_on, minutes, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, str(title or "").strip()[:300], str(platform or "").strip().lower()[:64],
                 day, length, clean_note, time.time()))
            row = con.execute("SELECT * FROM play_journal WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._entry(row)

    def add_automatic(self, *, title: str, platform: str, played_on, seconds: int,
                      source: str) -> dict:
        if source not in {"native", "browser"} or not 1 <= seconds <= MAX_MINUTES * 60:
            raise ValueError("Invalid automatic play session")
        key = self.key(title=title, platform=platform)
        with self._lock, self._connect() as con:
            cursor = con.execute(
                "INSERT INTO play_journal (game_key, title, platform, played_on, minutes, note,"
                " created_at, seconds, source) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?)",
                (key, title.strip()[:300], platform.lower()[:64], _played_on(played_on),
                 seconds // 60, time.time(), seconds, source))
            row = con.execute("SELECT * FROM play_journal WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return self._entry(row)

    @staticmethod
    def _entry(row: sqlite3.Row) -> dict:
        values = dict(row)
        item = {"id": int(values["id"]), "game_key": values["game_key"], "played_on": values["played_on"],
                "minutes": int(values["minutes"]), "note": values["note"]}
        if values["source"] != "manual":
            item.update(seconds=int(values["seconds"]), source=values["source"])
        return item

    def entries(self, game_key: str, limit: int = 200) -> list[dict]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT * FROM play_journal WHERE game_key = ?"
                " ORDER BY played_on DESC, id DESC LIMIT ?",
                (game_key, max(1, min(int(limit), 1000)))).fetchall()
        return [self._entry(r) for r in rows]

    def summary(self, game_key: str = "") -> dict:
        """Second-precision totals across all entries, not just a page of results."""
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT COALESCE(SUM(CASE WHEN source='manual' THEN minutes*60 ELSE seconds END),0), "
                "COUNT(DISTINCT game_key), COUNT(*) FROM play_journal WHERE (?='' OR game_key=?)",
                (game_key, game_key)).fetchone()
        return {"seconds": int(row[0]), "games": int(row[1]), "sessions": int(row[2])}

    def played_keys(self) -> set[str]:
        with self._lock, self._connect() as con:
            return {str(row[0]) for row in con.execute(
                "SELECT DISTINCT game_key FROM play_journal WHERE minutes>0 OR seconds>0")}

    def totals(self) -> dict:
        """Compatibility summary for the stats card and friend leaderboard."""
        summary = self.summary()
        return {"minutes": summary["seconds"] // 60, "games": summary["games"]}

    def delete_entry(self, entry_id) -> bool:
        with self._lock, self._connect() as con:
            return con.execute("DELETE FROM play_journal WHERE id = ?", (int(entry_id),)).rowcount > 0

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
        with self._lock, self._connect() as con:
            count = con.execute("SELECT COUNT(*) FROM play_screenshots WHERE game_key = ?",
                                (key,)).fetchone()[0]
            if count >= MAX_SCREENSHOTS_PER_GAME:
                raise ValueError(f"At most {MAX_SCREENSHOTS_PER_GAME} screenshots per game")
            target = self.shots_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)
            cur = con.execute(
                "INSERT INTO play_screenshots (game_key, file, content_type, size, caption, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (key, relative, ctype, len(data), str(caption or "").strip()[:MAX_CAPTION], time.time()))
            row = con.execute("SELECT * FROM play_screenshots WHERE id = ?",
                              (cur.lastrowid,)).fetchone()
        return self._shot(row)

    @staticmethod
    def _shot(row: sqlite3.Row) -> dict:
        return {"id": int(row["id"]), "game_key": row["game_key"], "caption": row["caption"],
                "size": int(row["size"]), "content_type": row["content_type"],
                "created_at": float(row["created_at"])}

    def screenshots(self, game_key: str) -> list[dict]:
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT * FROM play_screenshots WHERE game_key = ? ORDER BY id DESC",
                               (game_key,)).fetchall()
        return [self._shot(r) for r in rows]

    def screenshot_file(self, shot_id) -> tuple[bytes, str] | None:
        """The image bytes and the type they prove, or None."""
        with self._lock, self._connect() as con:
            row = con.execute("SELECT * FROM play_screenshots WHERE id = ?",
                              (int(shot_id),)).fetchone()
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
        with self._lock, self._connect() as con:
            row = con.execute("SELECT * FROM play_screenshots WHERE id = ?",
                              (int(shot_id),)).fetchone()
            if row is None:
                return False
            con.execute("DELETE FROM play_screenshots WHERE id = ?", (int(shot_id),))
            # The same image uploaded twice shares one file; keep it while
            # another row still points at it.
            still = con.execute("SELECT COUNT(*) FROM play_screenshots WHERE file = ?",
                                (row["file"],)).fetchone()[0]
        if not still:
            path = self.shots_dir / str(row["file"])
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        return True
