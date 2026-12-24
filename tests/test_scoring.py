import os
import shutil
import unittest
from pathlib import Path

import chess
import chess.engine

from blab import scoring
from blab.models import MATE_SCORE, AnalysisSettings

SETTINGS = AnalysisSettings(username="t", engine_path=Path("stockfish"))


def find_engine():
    """An installed Stockfish, or None: engine-backed tests are skipped without one."""
    for candidate in (os.environ.get("STOCKFISH_EXECUTABLE"), shutil.which("stockfish"), "/usr/games/stockfish"):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def info(score, pv=()):
    return {
        "score": chess.engine.PovScore(score, chess.WHITE),
        "pv": [chess.Move.from_uci(uci) for uci in pv],
    }


class FakeEngine:
    """analyse() from a table: position (without counters) -> (score from White's side, line)."""

    def __init__(self, table):
        self.table = table

    def analyse(self, board, limit, **kwargs):
        score, pv = self.table[board.epd()]
        if isinstance(score, int):
            score = chess.engine.Cp(score)
        return info(score, pv)


def after(fen, uci):
    board = chess.Board(fen)
    board.push_uci(uci)
    return board.epd()


class WinPercentTests(unittest.TestCase):
    def test_curve(self) -> None:
        self.assertEqual(scoring.win_percent(0), 50.0)
        self.assertAlmostEqual(scoring.win_percent(100), 59.1, places=1)
        self.assertAlmostEqual(scoring.win_percent(300) + scoring.win_percent(-300), 100)
        self.assertEqual(scoring.win_percent(MATE_SCORE - 1), scoring.win_percent(1000))

    def test_loss_is_never_negative(self) -> None:
        self.assertEqual(scoring.win_loss(0, 300), 0.0)
        self.assertGreater(scoring.win_loss(300, 0), 20)


class ScoreTests(unittest.TestCase):
    def test_mate_keeps_its_distance_and_side(self) -> None:
        mate = info(chess.engine.Mate(3))
        self.assertEqual(scoring.score_for_color(mate, chess.WHITE), (99_997, "M+3"))
        self.assertEqual(scoring.score_for_color(mate, chess.BLACK), (-99_997, "M-3"))
        self.assertEqual(scoring.mate_in(99_997), 3)
        self.assertEqual(scoring.mate_in(-99_997), -3)
        self.assertIsNone(scoring.mate_in(900))

    def test_mate_already_on_the_board(self) -> None:
        mated = info(chess.engine.Mate(0))  # White is checkmated
        self.assertEqual(scoring.score_for_color(mated, chess.WHITE), (-MATE_SCORE, "M-0"))
        self.assertEqual(scoring.score_for_color(mated, chess.BLACK), (MATE_SCORE, "M+0"))

    def test_centipawns_follow_the_side(self) -> None:
        self.assertEqual(scoring.score_for_color(info(chess.engine.Cp(120)), chess.BLACK), (-120, "-1.20"))

    def test_terminal_score(self) -> None:
        board = chess.Board()
        self.assertIsNone(scoring.terminal_score(board, chess.WHITE))
        for san in ["f3", "e5", "g4", "Qh4#"]:
            board.push_san(san)
        self.assertEqual(scoring.terminal_score(board, chess.BLACK), (MATE_SCORE, "M+0"))
        self.assertEqual(scoring.terminal_score(board, chess.WHITE), (-MATE_SCORE, "M-0"))
        stalemate = chess.Board("7k/5Q2/7K/8/8/8/8/8 b - - 0 1")
        self.assertEqual(scoring.terminal_score(stalemate, chess.WHITE), (0, "draw"))


class SeverityTests(unittest.TestCase):
    def test_levels(self) -> None:
        self.assertIsNone(scoring.severity(50, 10, SETTINGS))
        self.assertEqual(scoring.severity(50, -20, SETTINGS), "inaccuracy")
        self.assertEqual(scoring.severity(50, -80, SETTINGS), "mistake")
        self.assertEqual(scoring.severity(50, -250, SETTINGS), "blunder")

    def test_big_loss_in_a_decided_game_does_not_count(self) -> None:
        self.assertIsNone(scoring.severity(2500, 1200, SETTINGS))

    def test_short_mate_thrown_away_is_at_least_a_mistake(self) -> None:
        self.assertEqual(scoring.severity(MATE_SCORE - 3, 2500, SETTINGS), "mistake")
        self.assertIsNone(scoring.severity(MATE_SCORE - 4, 2500, SETTINGS))
        self.assertIsNone(scoring.severity(MATE_SCORE - 1, MATE_SCORE - 5, SETTINGS))


class GradeTests(unittest.TestCase):
    FEN = "7k/8/5K2/8/8/8/8/6Q1 w - - 0 1"  # Qg7 is mate

    def grade(self, fen, uci, best, table=None):
        engine = FakeEngine(table) if table is not None else None
        return scoring.grade_move(chess.Board(fen), chess.Move.from_uci(uci), best, engine, None)

    def test_saved_best_move_needs_no_engine(self) -> None:
        grade = self.grade(self.FEN, "g1g7", "g1g7")
        self.assertTrue(grade.correct)
        self.assertEqual(grade.verdict, "The best move.")

    def test_any_checkmate_is_right(self) -> None:
        fen = "k7/8/1K6/8/8/8/8/5Q1R w - - 0 1"
        self.assertTrue(self.grade(fen, "f1f8", "h1h8").correct)

    def test_without_engine_only_the_saved_move_counts(self) -> None:
        self.assertFalse(self.grade(chess.STARTING_FEN, "d2d4", "e2e4").correct)

    def test_close_alternative_is_right_and_worse_one_is_not(self) -> None:
        table = {
            after(chess.STARTING_FEN, "e2e4"): (40, ["e7e5"]),
            after(chess.STARTING_FEN, "d2d4"): (10, ["d7d5"]),
            after(chess.STARTING_FEN, "g2g4"): (-130, ["d7d5"]),
        }
        self.assertTrue(self.grade(chess.STARTING_FEN, "d2d4", "e2e4", table).correct)
        start, move = chess.Board(), chess.Move.from_uci("g2g4")
        loose = scoring.grade_move(start, move, "e2e4", FakeEngine(table), None, tolerance=20)
        self.assertTrue(loose.correct)
        grade = self.grade(chess.STARTING_FEN, "g2g4", "e2e4", table)
        self.assertFalse(grade.correct)
        self.assertEqual((grade.refutation_san, grade.refutation_uci), ("d5", "d7d5"))
        self.assertGreater(grade.win_drop, 10)
        self.assertNotIn("e4", grade.verdict)

    def test_black_is_graded_from_black_side(self) -> None:
        board = chess.Board()
        board.push_san("e4")
        table = {after(board.fen(), "e7e5"): (30, []), after(board.fen(), "g7g5"): (250, [])}
        self.assertFalse(self.grade(board.fen(), "g7g5", "e7e5", table).correct)

    def test_mate_in_one_must_be_played(self) -> None:
        table = {after(self.FEN, "g1a1"): (chess.engine.Mate(2), [])}
        grade = self.grade(self.FEN, "g1a1", "g1g7", table)
        self.assertFalse(grade.correct)
        self.assertIn("checkmate in one", grade.verdict)

    def test_longer_mate_accepts_any_forced_mate(self) -> None:
        fen = "7k/8/4K3/8/8/8/8/6Q1 w - - 0 1"
        table = {
            after(fen, "e6f7"): (chess.engine.Mate(1), []),
            after(fen, "e6f6"): (chess.engine.Mate(2), []),
            after(fen, "e6e5"): (900, []),
        }
        self.assertTrue(self.grade(fen, "e6f6", "e6f7", table).correct)
        self.assertFalse(self.grade(fen, "e6e5", "e6f7", table).correct)

    def test_a_mate_the_quick_look_misses_is_searched_deeper(self) -> None:
        fen = "7k/8/4K3/8/8/8/8/6Q1 w - - 0 1"
        slow, best = after(fen, "e6e5"), after(fen, "e6f7")
        quick = {best: (chess.engine.Mate(1), []), slow: (1200, [])}

        class Deeper(FakeEngine):
            def analyse(self, board, limit, **kwargs):
                if limit.depth > 14 and board.epd() == slow:
                    return info(chess.engine.Mate(3))
                return super().analyse(board, limit, **kwargs)

        def grade(engine):
            board, move = chess.Board(fen), chess.Move.from_uci("e6e5")
            return scoring.grade_move(board, move, "e6f7", engine, chess.engine.Limit(depth=14))

        # Best is mate in two here, so any other forced mate is right.
        self.assertTrue(grade(Deeper(quick)).correct)
        refused = grade(FakeEngine(quick))
        self.assertFalse(refused.correct)
        self.assertIn("quicker way", refused.verdict)

    def test_verdict_names_the_piece_that_falls(self) -> None:
        fen = "3rk3/8/8/8/8/8/8/3QK3 w - - 0 1"
        table = {after(fen, "d1d8"): (900, []), after(fen, "d1d2"): (-900, ["d8d2", "e1d2"])}
        grade = self.grade(fen, "d1d2", "d1d8", table)
        self.assertEqual(grade.verdict, "This lets Black win your queen on d2 for a rook.")

    def test_stalemate_is_explained(self) -> None:
        fen = "7k/8/6K1/8/8/8/8/5Q2 w - - 0 1"
        grade = self.grade(fen, "f1f7", "f1f8", {after(fen, "f1f8"): (0, [])})
        self.assertFalse(grade.correct)
        self.assertIn("stalemate", grade.verdict)


@unittest.skipUnless(find_engine(), "no Stockfish")
class EngineGradeTests(unittest.TestCase):
    def test_saved_answer_and_real_error(self) -> None:
        fen = "r1bqkb1r/pppp2pp/2n5/4pp1Q/2B1n3/1P6/PBPP1PPP/RN2K1NR b KQkq - 0 6"
        with chess.engine.SimpleEngine.popen_uci(find_engine()) as engine:
            limit = chess.engine.Limit(depth=10)
            board = chess.Board(fen)
            good = scoring.grade_move(board, chess.Move.from_uci("g7g6"), "g7g6", engine, limit)
            bad = scoring.grade_move(board, chess.Move.from_uci("e8e7"), "g7g6", engine, limit)
        self.assertTrue(good.correct)
        self.assertFalse(bad.correct)
        self.assertTrue(bad.verdict)
        self.assertEqual(bad.refutation_san, "Qf7+")


if __name__ == "__main__":
    unittest.main()
