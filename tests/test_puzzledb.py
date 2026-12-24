import io
import multiprocessing
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from unittest import mock

import chess

from blab import models, pack, puzzledb
from blab.errors import UserFacingError

try:
    import zstandard
except ImportError:
    zstandard = None

FEN = "4k3/8/8/8/8/8/4q3/4K2R b - - 0 1"


def row(puzzle_id, rating=800, themes="fork", popularity=95, plays=1000, moves="e2c4 h1h8", fen=FEN):
    """A line of the Lichess file: id, fen, moves, rating, rd, popularity, plays, themes, url, openings."""
    return [puzzle_id, fen, moves, str(rating), "75", str(popularity), str(plays), themes, "url", ""]


def ids(rows):
    return [puzzle["puzzle_id"] for puzzle in rows]


def _count_starter(home):  # runs in another process
    os.environ["BLAB_HOME"] = home
    return puzzledb.status()["count"]


class HomeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        env = mock.patch.dict(os.environ, {"BLAB_HOME": folder.name})
        env.start()
        self.addCleanup(env.stop)
        self.db = self.home / "p.sqlite"


class BuildTests(HomeTestCase):
    def test_filters_and_stored_shape(self) -> None:
        kept = puzzledb.build_from_rows(
            self.db,
            [
                row("good1", themes="crushing fork middlegame hangingPiece"),
                row("rated", rating=2500),
                row("theme", themes="long opening"),
                row("dislk", popularity=20),
                row("fresh", plays=3),
                row("illeg", moves="e2c4 h1a7"),
                row("long1", moves="e2c4 h1h8 e8d7 h8h7 d7d6 h7h6 d6d5 h6h5"),
                ["broken"],
            ],
        )
        self.assertEqual(kept, 1)
        self.assertEqual(
            puzzledb.get("good1", db_path=self.db),
            {
                "puzzle_id": "good1",
                "fen": "4k3/8/8/8/2q5/8/8/4K2R w - - 0 1",  # after the opponent's move
                "solution_uci": "h1h8",
                "rating": 800,
                "themes": "fork middlegame hangingPiece",
                "url": "https://lichess.org/training/good1",
            },
        )

    def test_cap_is_per_theme_and_band_and_spread_over_the_file(self) -> None:
        rows = [row(f"p{n:04d}", rating=700 + n % 200) for n in range(1000)]
        rows += [row("pin01", themes="pin"), row("both1", themes="pin fork")]
        chosen = {r[0] for r in puzzledb.select_rows(rows, cap=20)}
        self.assertIn("pin01", chosen)
        self.assertIn("both1", chosen)
        self.assertTrue(40 <= len(chosen) <= 42, len(chosen))
        self.assertTrue(any(name > "p0800" for name in chosen))
        self.assertTrue(any(name < "p0200" for name in chosen))
        self.assertEqual(chosen, {r[0] for r in puzzledb.select_rows(reversed(rows), cap=20)})

    def test_nothing_selected_keeps_the_old_file(self) -> None:
        puzzledb.build_from_rows(self.db, [row("good1")])
        with self.assertRaises(UserFacingError):
            puzzledb.build_from_rows(self.db, [])
        self.assertIsNotNone(puzzledb.get("good1", db_path=self.db))
        self.assertEqual([p.name for p in self.home.iterdir()], ["p.sqlite"])


class QueryTests(HomeTestCase):
    def build(self, rows) -> None:
        puzzledb.build_from_rows(self.db, rows)

    def query(self, themes, limit, **kwargs):
        return puzzledb.query(themes, limit, db_path=self.db, **kwargs)

    def test_nearest_ratings_first_then_wider(self) -> None:
        self.build([row(f"r{r}", rating=r) for r in range(400, 1500, 20)])
        near = self.query(["fork"], 8, rating=805)
        self.assertEqual(len(near), 8)
        self.assertTrue(all(705 <= p["rating"] <= 905 for p in near))
        everything = self.query(["fork"], 500, rating=805)
        self.assertEqual(len(everything), 55)
        self.assertEqual(len(set(ids(everything))), 55)
        self.assertTrue(self.query(["fork"], 3, rating=2900))  # nothing near: still something

    def test_exclude_seed_and_variety(self) -> None:
        self.build([row(f"p{n:03d}") for n in range(300)])
        first = ids(self.query(["fork"], 10, rating=800, seed=7))
        self.assertEqual(first, ids(self.query(["fork"], 10, rating=800, seed=7)))
        self.assertNotEqual(first, ids(self.query(["fork"], 10, rating=800, seed=8)))
        rest = ids(self.query(["fork"], 300, rating=800, exclude=set(first)))
        self.assertEqual(len(rest), 290)
        self.assertFalse(set(first) & set(rest))
        self.assertGreater(len({ids(self.query(["fork"], 1))[0] for _ in range(20)}), 5)

    def test_themes_take_turns(self) -> None:
        self.build([row(f"f{n:03d}") for n in range(100)] + [row(f"s{n}", themes="skewer") for n in range(5)])
        got = self.query(["fork", "skewer"], 6, rating=800)
        self.assertEqual(sum(p["themes"] == "skewer" for p in got), 3)
        self.assertEqual(self.query(["pin"], 5), [])
        self.assertEqual(self.query([], 5), [])
        self.assertEqual(self.query(["fork"], 0), [])

    def test_checkmates_only_when_asked_for(self) -> None:
        self.build(
            [row(f"m{n}", themes="mateIn1 hangingPiece") for n in range(5)]
            + [row("free1", themes="hangingPiece")]
        )
        self.assertEqual(ids(self.query(["hangingPiece"], 5, rating=800)), ["free1"])
        self.assertEqual(len(self.query(["mateIn1", "hangingPiece"], 6, rating=800)), 6)

    def test_skill_says_what_the_puzzle_asks_for(self) -> None:
        self.assertEqual(puzzledb.skill("hangingPiece mateIn1 short").category, "missed_mate")
        self.assertEqual(puzzledb.skill("hangingPiece").category, "missed_free_capture")
        self.assertEqual(puzzledb.skill("middlegame fork").label, "Fork")
        self.assertEqual(puzzledb.skill("defensiveMove").category, "hung_piece")
        self.assertEqual(puzzledb.skill("").hint, "")

    def test_missing_damaged_and_old_files_are_ignored(self) -> None:
        full = puzzledb.default_db_path()
        self.assertEqual(puzzledb.query(["fork"], 5, db_path=full), [])
        self.assertFalse(full.exists())
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"not a database at all" * 100)
        self.assertEqual(puzzledb.status()["source"], "starter")
        full.unlink()
        with closing(sqlite3.connect(full)) as con:  # what version 1 wrote
            con.execute("CREATE TABLE puzzles (puzzle_id TEXT, fen TEXT, best_uci TEXT, pv_uci TEXT)")
            con.execute("INSERT INTO puzzles VALUES ('old', 'x', 'y', 'z')")
            con.commit()
        self.assertFalse(puzzledb.available())
        self.assertEqual(puzzledb.status()["source"], "starter")
        self.assertIsNone(puzzledb.get("old"))
        self.assertTrue(puzzledb.query(["fork"], 3, rating=800))


class StarterPackTests(HomeTestCase):
    def test_every_packed_puzzle_is_legal(self) -> None:
        seen = set()
        for puzzle_id, fen, solution, rating, themes in pack.read():
            board = chess.Board(fen)
            self.assertTrue(board.is_valid(), puzzle_id)
            moves = solution.split()
            self.assertEqual(len(moves) % 2, 1, puzzle_id)  # ends with the player's move
            self.assertLessEqual(len(moves), 2 * puzzledb.MAX_USER_MOVES - 1)
            for uci in moves:
                board.push(board.parse_uci(uci))  # raises if not legal
            if "mateIn" in themes:
                self.assertTrue(board.is_checkmate(), puzzle_id)
            self.assertTrue(300 <= rating <= 1500, puzzle_id)
            seen.add(puzzle_id)
        self.assertGreaterEqual(len(seen), 5000)
        self.assertLessEqual(pack.PACK_FILE.stat().st_size, 400_000)

    def test_every_category_has_enough_near_each_level(self) -> None:
        self.assertEqual(set(puzzledb.CATEGORY_THEMES), set(models.CATEGORY_LABELS))
        for category, themes in puzzledb.CATEGORY_THEMES.items():
            for rating in (600, 800, 1000, 1200, 1400):
                with self.subTest(category=category, rating=rating):
                    got = puzzledb.query(themes, 20, rating=rating, seed=1)
                    self.assertEqual(len(got), 20)
                    if category not in ("missed_mate", "walked_into_mate"):
                        self.assertFalse([p for p in got if "mateIn" in p["themes"]])
                    self.assertTrue(all(abs(p["rating"] - rating) <= 300 for p in got))

    def test_full_download_wins_but_starter_ids_still_resolve(self) -> None:
        self.assertEqual(puzzledb.status()["source"], "starter")
        self.assertFalse(puzzledb.available())
        starter_id = ids(puzzledb.query(["fork"], 1))[0]
        puzzledb.build_from_rows(puzzledb.default_db_path(), [row("full1")])
        self.assertEqual(puzzledb.status(), {"count": 1, "source": "full"})
        self.assertEqual(ids(puzzledb.query(["fork"], 5)), ["full1"])
        self.assertEqual(puzzledb.get(starter_id)["puzzle_id"], starter_id)
        self.assertIsNone(puzzledb.get("nope"))

    def test_threads_and_processes_racing_to_unpack(self) -> None:
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(len(puzzledb.query(["fork"], 5))))
            for _ in range(6)
        ]
        with multiprocessing.get_context("spawn").Pool(2) as pool:
            pending = pool.map_async(_count_starter, [str(self.home)] * 2)
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            counts = pending.get(timeout=60)
        self.assertEqual(results, [5] * 6)
        self.assertEqual(len(set(counts)), 1)
        self.assertGreaterEqual(counts[0], 5000)
        files = [path.name for path in (self.home / "data").iterdir()]
        self.assertEqual(files, [puzzledb.starter_db_path().name])


class Response(io.BytesIO):
    def __init__(self, data: bytes, length: int) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(length)}


@unittest.skipUnless(zstandard, "zstandard is not installed")
class DownloadTests(HomeTestCase):
    def setUp(self) -> None:
        super().setUp()
        lines = ["PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags"]
        lines += [",".join(row(f"d{n:04d}")) for n in range(500)]
        text = "\n".join(lines) + "\n"
        self.data = zstandard.ZstdCompressor(level=1).compress(text.encode("utf-8"))

    def download(self, answer, **kwargs):
        behaviour = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
        with mock.patch("urllib.request.urlopen", **behaviour):
            return puzzledb.download_and_build(self.db, **kwargs)

    def test_success_with_progress(self) -> None:
        calls = []
        kept = self.download(Response(self.data, len(self.data)), progress_cb=lambda *a: calls.append(a))
        self.assertEqual(kept, 500)
        self.assertEqual(calls[-1], (1, 1))

    def test_failures_keep_what_is_there(self) -> None:
        puzzledb.build_from_rows(self.db, [row("good1")])
        half = len(self.data) // 2
        for answer in (
            Response(self.data[:half], len(self.data)),  # connection dropped
            Response(b"<html>captive portal</html>", 27),
            urllib.error.URLError("offline"),
            urllib.error.HTTPError("u", 503, "", {}, io.BytesIO()),
        ):
            with self.subTest(answer), self.assertRaisesRegex(UserFacingError, "still work"):
                self.download(answer)
        self.assertEqual(puzzledb.get("good1", db_path=self.db)["puzzle_id"], "good1")
        self.assertEqual([p.name for p in self.home.iterdir()], ["p.sqlite"])


if __name__ == "__main__":
    unittest.main()
