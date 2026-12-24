import json
import unittest
from pathlib import Path

import chess

from blab import classify, notes
from blab.models import CATEGORIES

FIXTURE = Path(__file__).parent / "fixtures" / "classified_positions.json"


def moves(text):
    return [chess.Move.from_uci(uci) for uci in text.split()]


def run(fen, move, best="", reply="", before=0, after=-300):
    return classify.classify(
        chess.Board(fen), chess.Move.from_uci(move), moves(best), moves(reply), before, after
    )


class HandCheckedPositions(unittest.TestCase):
    """Positions checked by a person: label, piece that falls, and the sentence about it."""

    def test_all(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases), 20)
        for case in cases:
            with self.subTest(fen=case["fen"], move=case["move"]):
                result = run(
                    case["fen"], case["move"], case["best_line"], case["reply_line"],
                    case["cp_before"], case["cp_after"],
                )
                self.assertEqual(result.category, case["category"])
                self.assertEqual(", ".join(result.motifs), case["motifs"])
                self.assertEqual(f"{result.lost_piece} {result.lost_square}".strip(), case["lost"])
                finding = {
                    "fen": case["fen"], "your_move_uci": case["move"], "pv_uci": case["best_line"],
                    "reply_uci": case["reply_line"], "eval_before_cp": case["cp_before"],
                    "eval_after_cp": case["cp_after"], "category": result.category,
                }
                self.assertEqual(notes.facts(finding)["what_happened"], case["what"])

    def test_every_category_is_covered(self) -> None:
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual({case["category"] for case in cases}, set(CATEGORIES))


class ReadLineTests(unittest.TestCase):
    def read(self, fen, line):
        board = chess.Board(fen)
        return classify.read_line(board, moves(line), board.turn)

    def test_equal_trade_wins_nothing(self) -> None:
        swing = self.read("4k3/2p5/3n4/8/5B2/8/8/4K3 w - - 0 1", "f4d6 c7d6")
        self.assertEqual(swing.net, 0)
        self.assertIsNone(swing.event)

    def test_equal_trade_first_is_crossed_out(self) -> None:
        # Queens come off, then the bishop takes a loose knight: the knight is the prize.
        swing = self.read("3qk3/8/8/8/6n1/8/4B3/3QK3 w - - 0 1", "d1d8 e8d8 e2g4")
        self.assertEqual((swing.net, swing.event, swing.piece), (3, 2, chess.KNIGHT))
        self.assertEqual(chess.square_name(swing.square), "g4")
        self.assertEqual(swing.given, [])

    def test_line_ending_in_the_middle_of_an_exchange_is_not_trusted(self) -> None:
        swing = self.read("4k3/2p5/3n4/8/5B2/8/8/4K3 w - - 0 1", "f4d6")
        self.assertIsNone(swing.event)

    def test_piece_is_named_by_where_it_started(self) -> None:
        swing = self.read("4k3/8/8/8/8/n7/8/R3K3 w - - 0 1", "a1a2 a3c4 a2c2 e8d8 c2c4")
        self.assertEqual(chess.square_name(swing.square), "a3")

    def test_promotion(self) -> None:
        swing = self.read("7k/P7/8/8/8/8/8/K7 w - - 0 1", "a7a8q h8g7")
        self.assertTrue(swing.promotes)
        self.assertIsNone(swing.piece)
        self.assertEqual(swing.net, 8)

    def test_en_passant(self) -> None:
        swing = self.read("4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1", "e5d6 e8d7")
        self.assertEqual((swing.piece, chess.square_name(swing.square)), (chess.PAWN, "d5"))


class RuleTests(unittest.TestCase):
    HANGING = "4k3/8/2p5/8/8/8/8/3QK1N1 w - - 0 1"

    def test_piece_that_was_lost_anyway_is_not_blamed_on_the_move(self) -> None:
        # The knight on a1 falls in both lines, so the move did not cost it.
        fen = "q3k3/8/8/8/8/8/6P1/N3K3 w - - 0 1"
        result = run(fen, "g2g3", best="g2g4 a8a1 e1e2", reply="a8a1 e1e2", after=-900)
        self.assertEqual(result.category, "positional_other")

    def test_what_falls_far_down_the_line_gives_no_label(self) -> None:
        # The knight on e5 only falls after four more moves: a deeper search may see it live.
        fen = "r3k3/p6p/8/4N3/8/8/P5PP/6K1 w - - 0 1"
        line = "a7a6 g2g3 a8b8 g3g4 b8b5 h2h3 b5e5 h3h4 e8d8"
        result = run(fen, "g1f1", best="g1f2", reply=line, after=-300)
        self.assertEqual((result.category, result.lost_piece), ("positional_other", ""))
        near = run(fen, "g1f1", best="g1f2", reply="a8b8 g2g3 b8b5 g3g4 b5e5 h2h3 e8d8")
        self.assertEqual((near.category, near.lost_square), ("hung_piece", "e5"))

    def test_mate_from_a_lost_position_is_not_walking_into_mate(self) -> None:
        fen = "r5k1/5ppp/8/8/8/8/5PPP/N5K1 w - - 0 1"
        lost = run(fen, "a1b3", "g2g3", "a8a1 b3a1", before=-900, after=-99_999)
        self.assertNotEqual(lost.category, "walked_into_mate")
        level = run(fen, "a1b3", "g2g3", "a8a1 b3a1", before=-100, after=-99_999)
        self.assertEqual(level.category, "walked_into_mate")

    def test_long_mate_given_up_for_nothing_else(self) -> None:
        fen = "7k/8/8/8/8/8/8/KR6 w - - 0 1"
        self.assertEqual(run(fen, "b1b2", before=99_990, after=500).category, "missed_mate")
        self.assertEqual(run(fen, "b1b2", before=99_990, after=900).category, "positional_other")

    def test_opponent_promoting_is_not_a_hanging_piece(self) -> None:
        fen = "8/8/8/8/8/7k/p7/2K5 w - - 0 1"
        result = run(fen, "c1d2", "c1b2", "a2a1q d2e2", after=-900)
        self.assertEqual((result.category, result.motifs), ("positional_other", ["promotion"]))

    def test_phase(self) -> None:
        self.assertEqual(classify.game_phase(chess.Board(), 5), "opening")
        self.assertEqual(classify.game_phase(chess.Board(), 15), "middlegame")
        self.assertEqual(classify.game_phase(chess.Board(self.HANGING), 5), "endgame")


if __name__ == "__main__":
    unittest.main()
