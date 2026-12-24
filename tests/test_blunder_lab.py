import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

import chess
import chess.engine
import chess.pgn

import blunder_lab as lab


def make_settings(**overrides) -> lab.AnalysisSettings:
    base = dict(
        username="tester",
        engine_path=Path("stockfish"),
        depth=10,
        movetime_ms=None,
        threads=None,
        hash_mb=None,
        skip_opening_plies=0,
        inaccuracy_cp=75,
        mistake_cp=150,
        blunder_cp=300,
        puzzle_min_loss_cp=150,
        puzzle_min_eval_cp=-50,
        max_pv_moves=6,
    )
    base.update(overrides)
    return lab.AnalysisSettings(**base)


class ScriptedEngine:
    """Stand-in for SimpleEngine.analyse: FEN -> (cp from White's POV, pv ucis)."""

    def __init__(self, script):
        self.script = script

    def analyse(self, board, limit):
        cp, pv = self.script[board.fen()]
        return {
            "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE),
            "pv": [chess.Move.from_uci(uci) for uci in pv],
        }


def build_game(white: str, black: str, ucis):
    """A mainline game plus the FEN before each ply (fens[i] = before ply i+1)."""
    game = chess.pgn.Game()
    game.headers["White"] = white
    game.headers["Black"] = black
    node = game
    board = chess.Board()
    fens = [board.fen()]
    for uci in ucis:
        move = chess.Move.from_uci(uci)
        node = node.add_variation(move)
        board.push(move)
        fens.append(board.fen())
    return game, fens


def make_finding(
    *,
    kind: str = "blunder",
    game_index: int = 1,
    theme: str = "capture, check",
    loss_cp: int = 300,
) -> lab.MoveFinding:
    return lab.MoveFinding(
        kind=kind,
        game_index=game_index,
        game_date="2026-06-16",
        time_class="rapid",
        url=f"https://example.com/game/{game_index}",
        event="Test",
        white="player",
        black=f"opponent-{game_index}",
        user_color="White",
        ply=12,
        move_number=6,
        fen=chess.STARTING_FEN,
        your_move_san="e4",
        your_move_uci="e2e4",
        best_move_san="Nf3",
        best_move_uci="g1f3",
        loss_cp=loss_cp,
        eval_before_cp=100,
        eval_after_cp=-200,
        eval_before="+1.00",
        eval_after="-2.00",
        pv_san="Nf3",
        pv_uci="g1f3",
        theme=theme,
    )


class BlunderLabTests(unittest.TestCase):
    def test_parse_move_accepts_san_and_uci(self) -> None:
        board = chess.Board()

        self.assertEqual(lab.parse_move(board, "e4"), chess.Move.from_uci("e2e4"))
        self.assertEqual(lab.parse_move(board, "g1f3"), chess.Move.from_uci("g1f3"))
        self.assertIsNone(lab.parse_move(board, "e5"))

    def test_terminal_score_handles_mate_and_draw(self) -> None:
        board = chess.Board()
        for san in ["f3", "e5", "g4", "Qh4#"]:
            board.push_san(san)

        self.assertEqual(lab.terminal_score(board, chess.BLACK), (lab.MATE_SCORE, "M+0"))
        self.assertEqual(lab.terminal_score(board, chess.WHITE), (-lab.MATE_SCORE, "M-0"))

        stalemate = chess.Board("7k/5Q2/7K/8/8/8/8/8 b - - 0 1")
        self.assertEqual(lab.terminal_score(stalemate, chess.WHITE), (0, "draw"))
        self.assertEqual(lab.terminal_score(stalemate, chess.BLACK), (0, "draw"))

    def test_render_board_orients_for_both_sides(self) -> None:
        board = chess.Board()

        white_lines = lab.render_board(board, chess.WHITE).splitlines()
        self.assertEqual(white_lines[0], "8 r n b q k b n r")
        self.assertEqual(white_lines[-1], "  a b c d e f g h")

        black_lines = lab.render_board(board, chess.BLACK).splitlines()
        self.assertEqual(black_lines[0], "1 R N B K Q B N R")
        self.assertEqual(black_lines[-1], "  h g f e d c b a")

    def test_safe_extract_tar_rejects_path_traversal(self) -> None:
        data = b"bad"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            member = tarfile.TarInfo("../evil.txt")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        buffer.seek(0)

        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(fileobj=buffer) as archive:
                with self.assertRaises(lab.UserFacingError):
                    lab.safe_extract_tar(archive, Path(tmp))

    def test_safe_extract_tar_rejects_symlink_escape(self) -> None:
        # A symlink out of dest plus a file written through it defeats a pure
        # name check; both members must be refused before anything extracts.
        data = b"bad"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            link = tarfile.TarInfo("escape")
            link.type = tarfile.SYMTYPE
            link.linkname = "/tmp"
            archive.addfile(link)
            member = tarfile.TarInfo("escape/evil.txt")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        buffer.seek(0)

        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(fileobj=buffer) as archive:
                with self.assertRaises(lab.UserFacingError):
                    lab.safe_extract_tar(archive, Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_safe_extract_zip_rejects_path_traversal(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w") as archive:
            archive.writestr("../evil.txt", "bad")
        buffer.seek(0)

        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(buffer) as archive:
                with self.assertRaises(lab.UserFacingError):
                    lab.safe_extract_zip(archive, Path(tmp))

    def test_study_focus_summarizes_themes_and_games(self) -> None:
        findings = [
            make_finding(game_index=1, kind="blunder", theme="capture, check"),
            make_finding(game_index=1, kind="mistake", theme="capture"),
            make_finding(game_index=2, kind="inaccuracy", theme="best move"),
        ]
        settings = make_settings(username="player", skip_opening_plies=8)

        lines = lab.study_focus_lines(findings, findings[:1], settings)
        text = "\n".join(lines)

        self.assertIn("Most repeated themes: capture (2)", text)
        self.assertIn("2026-06-16 player vs opponent-1", text)
        self.assertIn("2 finding(s), 1 blunder(s), 1 puzzle(s)", text)

    def test_run_username_handles_underscores(self) -> None:
        self.assertEqual(lab.run_username("player_20260101_000000"), "player")
        self.assertEqual(lab.run_username("test_user_20260101_000000"), "test_user")
        self.assertEqual(lab.run_username("customdir"), "customdir")


class AnalyzeGameTests(unittest.TestCase):
    """Pipeline tests with a scripted engine.

    These pin the point-of-view convention (loss_cp = eval_before - eval_after,
    both from the mover's side): if a sign flips, losses become 0 or negative
    and these findings disappear.
    """

    def analyze(self, game, script, username="tester"):
        source = lab.GameSource(game=game, raw_game={}, archive_url="")
        return lab.analyze_game(
            source=source,
            game_index=1,
            settings=make_settings(username=username),
            engine=ScriptedEngine(script),
            limit=None,
        )

    def test_white_blunder_becomes_finding_and_puzzle(self) -> None:
        game, fens = build_game("Tester", "Opponent", ["e2e4", "e7e5", "g1f3", "b8c6"])
        script = {
            fens[0]: (30, ["e2e4"]),      # played the best move -> never flagged
            fens[2]: (50, ["d2d4"]),      # before 2.Nf3: best was d4 at +0.50
            fens[3]: (-250, ["d8h4"]),    # after 2.Nf3: -2.50 -> 300 cp loss
        }
        findings, puzzles = self.analyze(game, script)

        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding.kind, "blunder")
        self.assertEqual(finding.loss_cp, 300)
        self.assertEqual(finding.eval_before_cp, 50)
        self.assertEqual(finding.eval_after_cp, -250)
        self.assertEqual(finding.best_move_uci, "d2d4")
        self.assertEqual(finding.your_move_san, "Nf3")
        self.assertEqual(finding.user_color, "White")
        self.assertTrue(finding.category)
        self.assertEqual(puzzles, [finding])

    def test_black_findings_score_from_black_pov(self) -> None:
        # Scripted evals are from White's POV; Black's loss must invert them.
        game, fens = build_game("Other", "Tester", ["e2e4", "e7e5", "g1f3"])
        script = {
            fens[1]: (30, ["g8f6"]),   # before 1...e5: Black at -0.30, best Nf6
            fens[2]: (220, ["g1f3"]),  # after 1...e5: Black at -2.20 -> 190 cp loss
        }
        findings, puzzles = self.analyze(game, script)

        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding.kind, "mistake")
        self.assertEqual(finding.loss_cp, 190)
        self.assertEqual(finding.eval_before_cp, -30)
        self.assertEqual(finding.eval_after_cp, -220)
        self.assertEqual(finding.user_color, "Black")
        self.assertEqual(puzzles, [finding])

    def test_eval_floor_keeps_finding_but_gates_puzzle(self) -> None:
        # Already losing before the mistake: report it, but no "clean tactic" puzzle.
        game, fens = build_game("Tester", "Opponent", ["e2e4", "e7e5", "g1f3", "b8c6"])
        script = {
            fens[0]: (30, ["e2e4"]),
            fens[2]: (-300, ["d2d4"]),
            fens[3]: (-700, ["d8h4"]),
        }
        findings, puzzles = self.analyze(game, script)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].kind, "blunder")
        self.assertEqual(findings[0].loss_cp, 400)
        self.assertEqual(puzzles, [])

    def test_small_losses_are_not_flagged(self) -> None:
        game, fens = build_game("Tester", "Opponent", ["e2e4", "e7e5", "g1f3", "b8c6"])
        script = {
            fens[0]: (30, ["e2e4"]),
            fens[2]: (50, ["d2d4"]),
            fens[3]: (10, ["d8h4"]),  # only 40 cp lost, below the 75 cp threshold
        }
        findings, puzzles = self.analyze(game, script)

        self.assertEqual(findings, [])
        self.assertEqual(puzzles, [])


if __name__ == "__main__":
    unittest.main()
