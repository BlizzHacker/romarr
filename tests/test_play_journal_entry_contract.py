"""Check the journal JSON contract against real SQLite rows."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from romarr.play_journal import PlayJournal


class JournalRowContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_manual_row_preserves_response_shape(self):
        journal = PlayJournal(self.root / "backlog.db", self.root / "images")
        item = journal.add_entry(
            title="Test Game", platform="nes", played_on="2020-01-02",
            minutes="42", note="Manual session",
        )
        self.assertEqual(item, {
            "id": 1, "game_key": "nes:test game", "played_on": "2020-01-02",
            "minutes": 42, "note": "Manual session",
        })
        self.assertIs(type(item["minutes"]), int)
        self.assertEqual(journal.entries(item["game_key"]), [item])
        (self.root / "backlog.db").unlink()

    def test_automatic_rows_preserve_seconds_and_source(self):
        journal = PlayJournal(self.root / "backlog.db", self.root / "images")
        for source, seconds in [("native", 65), ("browser", 121)]:
            item = journal.add_automatic(
                title="Test Game", platform="nes", played_on="2020-01-02",
                seconds=seconds, source=source,
            )
            self.assertEqual(item["minutes"], seconds // 60)
            self.assertEqual(item["seconds"], seconds)
            self.assertIs(type(item["seconds"]), int)
            self.assertEqual(item["source"], source)
            self.assertEqual(journal.entries(item["game_key"])[0], item)
        (self.root / "backlog.db").unlink()

    def test_legacy_database_is_migrated_without_changing_old_rows(self):
        path = self.root / "backlog.db"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE play_journal (id INTEGER PRIMARY KEY, game_key TEXT NOT NULL,"
                " title TEXT NOT NULL, platform TEXT NOT NULL, played_on TEXT NOT NULL,"
                " minutes INTEGER NOT NULL, note TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            connection.execute(
                "INSERT INTO play_journal VALUES (19, 'nes:test game', 'Test Game',"
                " 'nes', '2020-01-02', 5, 'Legacy note', 0)"
            )
        journal = PlayJournal(path, self.root / "images")
        self.assertEqual(journal.entries("nes:test game"), [{
            "id": 19, "game_key": "nes:test game", "played_on": "2020-01-02",
            "minutes": 5, "note": "Legacy note",
        }])
        self.assertEqual(journal.summary(), {"seconds": 300, "games": 1, "sessions": 1})
        path.unlink()
