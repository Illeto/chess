import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chess

from blab import progress


def make_old_store(path: Path, rows) -> None:
    """A v1 progress.db. ``rows``: (username, fen, best_uci, reps, interval_days, due, attempts)."""
    con = sqlite3.connect(str(path))
    con.execute(
        "CREATE TABLE srs (username TEXT NOT NULL, puzzle_key TEXT NOT NULL, category TEXT, "
        "ease REAL NOT NULL, reps INTEGER NOT NULL, interval_days REAL NOT NULL, "
        "due REAL NOT NULL, attempts INTEGER NOT NULL, correct INTEGER NOT NULL, "
        "last_ts REAL NOT NULL, PRIMARY KEY (username, puzzle_key))"
    )
    for username, fen, best, reps, interval, due, attempts in rows:
        con.execute(
            "INSERT INTO srs VALUES (?, ?, 'hung_piece', 2.6, ?, ?, ?, ?, ?, 1000.0)",
            (username, progress.puzzle_key(fen, best), reps, interval, due, attempts, reps),
        )
    con.commit()
    con.close()


class OldHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "old progress.db"

    def test_key_matches_the_v1_format(self) -> None:
        self.assertEqual(progress.puzzle_key("A", "a1a2"), "c028d815b1cdfb97881ca441")

    def test_found_in_any_letter_case_and_left_unchanged(self) -> None:
        make_old_store(self.db, [("Anna", chess.STARTING_FEN, "e2e4", 2, 6.0, 5000.0, 3)])
        content = self.db.read_bytes()
        found = progress.old_history("anna", chess.STARTING_FEN, "e2e4", self.db)
        self.assertEqual((found["reps"], found["interval_days"], found["attempts"]), (2, 6.0, 3))
        self.assertIsNone(progress.old_history("bob", chess.STARTING_FEN, "e2e4", self.db))
        self.assertEqual(self.db.read_bytes(), content)

    def test_found_when_the_best_move_has_changed(self) -> None:
        make_old_store(
            self.db,
            [
                ("anna", chess.STARTING_FEN, "d2d4", 1, 1.0, 1.0, 1),
                ("anna", chess.STARTING_FEN, "e2e4", 2, 6.0, 2.0, 2),
            ],
        )
        self.assertEqual(
            progress.old_history("anna", chess.STARTING_FEN, "e2e4", self.db)["reps"], 2
        )
        self.assertIsNotNone(progress.old_history("anna", chess.STARTING_FEN, "g1f3", self.db))

    def test_missing_or_damaged_store_is_no_history(self) -> None:
        self.assertIsNone(progress.old_history("anna", chess.STARTING_FEN, "e2e4", self.db))
        self.assertFalse(self.db.exists())
        self.db.write_bytes(b"not a database at all, just some text")
        self.assertIsNone(progress.old_history("anna", chess.STARTING_FEN, "e2e4", self.db))

    def test_location(self) -> None:
        with mock.patch.dict(os.environ, {"BLAB_HOME": "/some/home"}):
            os.environ.pop("BLAB_PROGRESS_DB", None)
            self.assertEqual(progress.default_db_path(), Path("/some/home/progress.db"))
            os.environ["BLAB_PROGRESS_DB"] = str(self.db)
            self.assertEqual(progress.default_db_path(), self.db)


if __name__ == "__main__":
    unittest.main()
