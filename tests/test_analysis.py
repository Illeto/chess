import csv
import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chess
import chess.engine
import chess.pgn

from blab import analysis
from blab.errors import UserFacingError
from blab.models import AnalysisSettings, GameSource, MoveFinding
from tests.test_scoring import find_engine

SAMPLE = Path(__file__).parent / "fixtures" / "sample_games.pgn"


def settings(**overrides) -> AnalysisSettings:
    base = dict(username="Tester", engine_path=Path("stockfish"))
    base.update(overrides)
    return AnalysisSettings(**base)


def source(pgn, **kwargs) -> GameSource:
    return GameSource(game=chess.pgn.read_game(io.StringIO(pgn)), **kwargs)


class ScriptedEngine:
    """analyse() from a table: SAN moves so far -> (cp from White's side, best line).

    Positions not in the table are level, with the first legal move as best line.
    """

    options = {}

    def __init__(self, table):
        self.table = {}
        for played, (cp, line) in table.items():
            board = chess.Board()
            for san in played.split():
                board.push_san(san)
            pv = []
            after = board.copy()
            for san in line.split():
                pv.append(after.push_san(san))
            self.table[board.epd()] = (cp, pv)
        self.tokens = set()

    def analyse(self, board, limit, game=None, root_moves=None, **kwargs):
        self.tokens.add(id(game))
        cp, pv = self.table.get(board.epd(), (0, [next(iter(board.legal_moves))]))
        if root_moves is not None:
            cp, pv = 0, [root_moves[0]]
        score = cp if isinstance(cp, chess.engine.Score) else chess.engine.Cp(cp)
        return {"score": chess.engine.PovScore(score, chess.WHITE), "pv": pv}

    def quit(self):
        pass


def analyze(pgn, table, **overrides):
    return analysis.analyze_game(source(pgn), 1, settings(**overrides), ScriptedEngine(table))


SCHOLAR = {
    # 1.e4 e5 2.Qh5 Nf6?? drops the e-pawn; the best is Nc6.
    "e4 e5 Qh5": (0, "Nc6 Bc4 g6"),
    "e4 e5 Qh5 Nf6": (150, "Qxe5+ Be7 Nc3"),
}


class AnalyzeGameTests(unittest.TestCase):
    """The scripted engine pins the point of view: with a flipped sign the losses vanish."""

    def test_black_error_is_scored_from_black_side(self) -> None:
        result = analyze('[White "Other"]\n[Black "TESTER"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nf6 1-0', {
            **SCHOLAR, "e4": (20, "e5"),
        })
        self.assertEqual((result.user_color, result.opponent, result.result), ("Black", "Other", "loss"))
        self.assertEqual(result.moves_analyzed, 2)
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        self.assertEqual((finding.your_move_san, finding.best_move_san), ("Nf6", "Nc6"))
        self.assertEqual((finding.eval_before_cp, finding.eval_after_cp), (0, -150))
        self.assertEqual((finding.kind, finding.category), ("mistake", "dropped_pawn"))
        self.assertEqual((finding.lost_piece, finding.lost_square), ("pawn", "e5"))
        self.assertEqual((finding.ply, finding.move_number), (4, 2))
        self.assertEqual(finding.reply_san, "Qxe5+ Be7 Nc3")
        self.assertEqual(finding.puzzle_type, "safe")
        self.assertEqual(finding.solution_uci, "b8c6")
        self.assertAlmostEqual(result.total_win_loss, finding.win_loss)

    def test_white_side(self) -> None:
        table = {
            "": (20, "e4"),
            "e4 e5": (30, "Nf3"),
            "e4 e5 Ba6": (-300, "Nxa6 Nf3"),
        }
        result = analyze('[White "Tester"]\n[Black "Other"]\n\n1. e4 e5 2. Ba6 Nxa6 *', table)
        finding = result.findings[0]
        self.assertEqual((finding.kind, finding.category), ("blunder", "hung_piece"))
        self.assertEqual(finding.material_lost, 3)

    def test_winning_puzzle_needs_a_clear_best_move(self) -> None:
        table = {
            "e4 e5 Nf3 Qg5": (400, "Nxg5 h6 Nf3"),
            "e4 e5 Nf3 Qg5 d3": (-50, "Qxg2 Rg1"),
        }
        pgn = '[White "Tester"]\n[Black "Other"]\n\n1. e4 e5 2. Nf3 Qg5 3. d3 Qg6 *'
        finding = [f for f in analyze(pgn, table).findings if f.your_move_san == "d3"][0]
        self.assertEqual((finding.category, finding.puzzle_type), ("missed_free_capture", "win"))
        self.assertEqual(finding.solution_uci, "f3g5")
        with mock.patch.object(analysis, "CLEAR_GAP", 60):
            finding = [f for f in analyze(pgn, table).findings if f.your_move_san == "d3"][0]
        self.assertEqual(finding.puzzle_type, "")

    def test_lost_positions_make_no_puzzles(self) -> None:
        table = {"e4 e5 Qh5": (200, "Nc6"), "e4 e5 Qh5 Nf6": (700, "Qxe5+ Be7")}
        result = analyze('[White "Other"]\n[Black "Tester"]\n\n1. e4 e5 2. Qh5 Nf6 *', table)
        self.assertEqual([f.puzzle_type for f in result.findings], [""])

    def test_missed_mate_is_kept_although_still_winning(self) -> None:
        table = {
            "e4 e5 Qh5 Nc6 Bc4 Nf6": (chess.engine.Mate(1), "Qxf7#"),
            "e4 e5 Qh5 Nc6 Bc4 Nf6 Qxe5+": (1500, "Nxe5"),
        }
        pgn = '[White "Tester"]\n[Black "Other"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxe5+ Nxe5 *'
        finding = analyze(pgn, table).findings[-1]
        self.assertEqual((finding.kind, finding.category), ("mistake", "missed_mate"))
        self.assertTrue(finding.study_worthy)
        self.assertEqual((finding.eval_before, finding.puzzle_type), ("M+1", "win"))

    def test_a_move_that_still_forces_checkmate_is_no_missed_mate(self) -> None:
        played = "e4 e5 Qh5 Nc6 Bc4 Nf6"

        class Deeper(ScriptedEngine):
            def analyse(self, board, limit, **kwargs):
                info = super().analyse(board, limit, **kwargs)
                if limit.depth > AnalysisSettings.verify_depth and not board.turn:
                    info["score"] = chess.engine.PovScore(chess.engine.Mate(4), chess.WHITE)
                return info

        table = {
            played: (chess.engine.Mate(3), "Qxf7#"),
            f"{played} Qxe5+": (1500, "Nxe5"),
        }
        pgn = '[White "Tester"]\n[Black "Other"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxe5+ Nxe5 *'
        for engine, found in ((ScriptedEngine(table), 1), (Deeper(table), 0)):
            result = analysis.analyze_game(source(pgn), 1, settings(), engine)
            self.assertEqual(len([f for f in result.findings if f.your_move_san == "Qxe5+"]), found)

    def test_clock(self) -> None:
        pgn = (
            '[White "Other"]\n[Black "Tester"]\n[TimeControl "60+2"]\n\n'
            "1. e4 {[%clk 0:01:00]} e5 {[%clk 0:00:55]} 2. Qh5 {[%clk 0:00:59]} Nf6 {[%clk 0:00:47.5]} *"
        )
        finding = analyze(pgn, SCHOLAR).findings[0]
        self.assertEqual((finding.clock_left, finding.seconds_spent), (47.5, 9.5))

    def test_let_slip(self) -> None:
        moves = "e4 e5 Nf3 d6 Bc4 h6"
        table = {
            "e4 e5": (350, "Nf3"),
            "e4 e5 Nf3 d6": (400, "Bc4"),
        }
        pgn = '[White "Tester"]\n[Black "Other"]\n[Result "%s"]\n\n1. e4 e5 2. Nf3 d6 3. Bc4 h6 %s'
        lost = analyze(pgn % ("0-1", "0-1"), table)
        board = chess.Board()
        for san in moves.split()[:2]:
            board.push_san(san)
        self.assertEqual((lost.let_slip_fen, lost.let_slip_eval_cp, lost.let_slip_ply), (board.fen(), 350, 3))
        self.assertIsNone(analyze(pgn % ("1-0", "1-0"), table).let_slip_fen)

    def test_player_not_in_game(self) -> None:
        self.assertIn("did not play", analyze('[White "A"]\n[Black "B"]\n\n1. e4 *', {}).error)

    def test_skip_opening(self) -> None:
        pgn = '[White "Other"]\n[Black "Tester"]\n\n1. e4 e5 2. Qh5 Nf6 *'
        self.assertEqual(analyze(pgn, SCHOLAR, skip_opening_plies=4).moves_analyzed, 0)


class DescribeGameTests(unittest.TestCase):
    def test_headers(self) -> None:
        game = source(
            '[White "Tester"]\n[Black "Other"]\n[Result "1/2-1/2"]\n[WhiteElo "700"]\n[BlackElo "?"]\n'
            '[UTCDate "2026.01.02"]\n[UTCTime "03:04:05"]\n[TimeControl "300+5"]\n[ECO "C34"]\n'
            '[ECOUrl "https://x.test/openings/Kings-Gambit-Accepted-3...d5-4.exd5"]\n'
            '[Link "javascript:alert(1)"]\n\n1. e4 1/2-1/2'
        )
        result = analysis._describe_game(game, settings())
        self.assertEqual((result.result, result.user_rating, result.opponent_rating), ("draw", 700, None))
        self.assertEqual((result.game_date, result.played_at), ("2026-01-02", 1767323045))
        self.assertEqual((result.time_class, result.eco, result.opening), ("blitz", "C34", "Kings Gambit Accepted"))
        self.assertEqual(result.url, "")
        self.assertTrue(result.game_key)

    def test_time_controls(self) -> None:
        self.assertEqual(analysis.parse_time_control("600+5"), (600.0, 5.0))
        self.assertEqual(analysis.parse_time_control("1/86400"), (None, 0.0))


class RunTests(unittest.TestCase):
    PGN = '[White "Other"]\n[Black "Tester"]\n[Date "2026.01.0%d"]\n\n1. e4 e5 2. Qh5 Nf6 *'

    def run_games(self, engine, count=3, **kwargs):
        with mock.patch.object(analysis, "open_engine", return_value=engine):
            return analysis.run_analysis(settings(), [source(self.PGN % i) for i in range(1, count + 1)], **kwargs)

    def test_each_game_is_reported_and_starts_fresh(self) -> None:
        engine = ScriptedEngine(SCHOLAR)
        seen, phases = [], []
        results = self.run_games(engine, on_game=seen.append, progress_cb=lambda *a: phases.append(a[:3]))
        self.assertEqual(seen, results)
        self.assertEqual(phases, [("analyzing", i, 3) for i in range(4)] + [("done", 3, 3)])
        self.assertEqual([f.game_index for r in results for f in r.findings], [1, 2, 3])

    def test_one_bad_game_does_not_stop_the_rest(self) -> None:
        real = analysis.analyze_game

        def flaky(src, index, *args):
            if index == 2:
                raise chess.engine.EngineTerminatedError("gone")
            return real(src, index, *args)

        with mock.patch.object(analysis, "analyze_game", side_effect=flaky):
            results = self.run_games(ScriptedEngine(SCHOLAR))
        self.assertEqual([bool(r.error) for r in results], [False, True, False])
        self.assertEqual(results[1].opponent, "Other")

    def test_a_hung_engine_is_replaced(self) -> None:
        class Hung(ScriptedEngine):
            def analyse(self, board, limit, **kwargs):
                hung_limits.append(limit)
                raise asyncio.TimeoutError()

            def close(self):
                closed.append(self)

        hung_limits, closed = [], []
        engines = iter([Hung({}), ScriptedEngine(SCHOLAR)])
        with mock.patch.object(analysis, "open_engine", side_effect=lambda _: next(engines)):
            results = analysis.run_analysis(settings(), [source(self.PGN % i) for i in (1, 2)])
        self.assertTrue(results[0].error.startswith("Engine"))
        self.assertEqual(results[1].error, "")
        self.assertEqual(len(closed), 1)
        self.assertIsNotNone(hung_limits[0].time)  # or python-chess waits for ever

    def test_stop_keeps_finished_games(self) -> None:
        done = []
        results = self.run_games(ScriptedEngine(SCHOLAR), on_game=done.append, should_stop=lambda: len(done) == 1)
        self.assertEqual(len(results), 1)

    def test_missing_engine_is_a_plain_error(self) -> None:
        with self.assertRaises(UserFacingError):
            analysis.run_analysis(settings(engine_path=Path("/no/such/engine")), [])


class OutputTests(unittest.TestCase):
    def test_files(self) -> None:
        with mock.patch.object(analysis, "open_engine", return_value=ScriptedEngine(SCHOLAR)):
            results = analysis.run_analysis(settings(), [source(RunTests.PGN % 1), source('[White "A"]\n\n1. e4 *')])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "new" / "run"
            analysis.write_outputs(settings(), results, out)
            self.assertEqual(
                sorted(p.name for p in out.iterdir()),
                ["blunders.csv", "puzzles.csv", "puzzles.pgn", "raw_games.pgn", "report.md"],
            )
            with (out / "puzzles.csv").open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(set(rows[0]), set(MoveFinding.__dataclass_fields__))
            self.assertEqual(rows[0]["best_move_uci"], "b8c6")
            report = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("White plays Qxe5+ and wins your pawn on e5", report)
            self.assertIn("could not be analysed", report)
            puzzle = chess.pgn.read_game(io.StringIO((out / "puzzles.pgn").read_text(encoding="utf-8")))
            self.assertEqual(puzzle.next().san(), "Nc6")


@unittest.skipUnless(find_engine(), "no Stockfish")
class EngineTests(unittest.TestCase):
    def test_same_game_gives_the_same_answers(self) -> None:
        games = []
        with SAMPLE.open(encoding="utf-8") as handle:
            for _ in range(2):
                games.append(GameSource(game=chess.pgn.read_game(handle)))
        config = settings(
            username="sample_player", engine_path=Path(find_engine()), depth=6, verify_depth=8, threads=1
        )
        both = analysis.run_analysis(config, games)
        alone = analysis.run_analysis(config, games[1:])
        self.assertTrue(both[1].findings)
        strip = lambda found: [{**vars(f), "game_index": 0} for f in found]
        self.assertEqual(strip(both[1].findings), strip(alone[0].findings))
        for finding in both[0].findings + both[1].findings:
            if finding.puzzle_type:
                self.assertTrue(finding.solution_uci.startswith(finding.best_move_uci))
                board = chess.Board(finding.fen)
                for uci in finding.solution_uci.split():
                    board.push_uci(uci)  # raises if illegal


if __name__ == "__main__":
    unittest.main()
