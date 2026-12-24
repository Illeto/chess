import json
import unittest
from pathlib import Path

import chess

from blab import notes
from blab.lessons import CATEGORY_CONCEPTS
from blab.models import CATEGORIES

FIXTURE = Path(__file__).parent / "fixtures" / "classified_positions.json"


def finding(case):
    return {
        "fen": case["fen"], "your_move_uci": case["move"], "pv_uci": case["best_line"],
        "reply_uci": case["reply_line"], "eval_before_cp": str(case["cp_before"]),
        "eval_after_cp": str(case["cp_after"]), "category": case["category"],
    }


CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))


def values(before, after):
    return {"eval_before_cp": before, "eval_after_cp": after}


class VerdictTests(unittest.TestCase):
    def test_words(self) -> None:
        self.assertEqual(notes.verdict(values(500, -500)), "You were winning, now you are losing.")
        self.assertEqual(notes.verdict(values(500, 150)), "You were winning, now you are only a little better.")
        self.assertEqual(notes.verdict(values(150, 0)), "You were better, now you are about even.")
        self.assertEqual(notes.verdict(values(900, 500)), "You are still winning, but by less than before.")
        self.assertIn("already losing", notes.verdict(values(-400, -900)))

    def test_mates(self) -> None:
        self.assertIn("forced checkmate, now you are losing", notes.verdict(values(99_998, -400)))
        self.assertIn("still winning", notes.verdict(values(99_998, 900)))
        self.assertIn("getting checkmated", notes.verdict(values(0, -99_998)))

    def test_stored_win_chances_as_text(self) -> None:
        row = {"win_before": "80.1", "win_after": "20.0", "eval_before_cp": "", "eval_after_cp": ""}
        self.assertEqual(notes.verdict(row), "You were winning, now you are losing.")


class NoteTests(unittest.TestCase):
    def test_every_square_and_piece_named_is_really_there(self) -> None:
        """"your knight on e4" must be true on the board right after the move."""
        import re

        for case in CASES:
            board = chess.Board(case["fen"])
            user = board.turn
            after = board.copy()
            after.push_uci(case["move"])
            text = notes.note(finding(case))
            for piece, square in re.findall(r"your (\w+) on ([a-h][1-8])", text):
                with self.subTest(text=text):
                    # A tactic can come one move later, once the piece has moved.
                    boards = [after]
                    for uci in case["reply_line"].split()[:3]:
                        boards.append(boards[-1].copy())
                        boards[-1].push_uci(uci)
                    found = [b.piece_at(chess.parse_square(square)) for b in boards]
                    wanted = chess.Piece(chess.PIECE_NAMES.index(piece), user)
                    self.assertIn(wanted, found)

    def test_no_numbers_or_jargon(self) -> None:
        for case in CASES:
            text = notes.note(finding(case)).lower()
            for word in ("centipawn", "eval", "engine", "cp", "none"):
                self.assertNotIn(word, text)

    def test_example_from_the_design(self) -> None:
        case = next(c for c in CASES if c["lost"] == "knight e4" and c["reply_line"].startswith("f5e4"))
        self.assertEqual(
            notes.note(finding(case)),
            "After Nb4, White plays Qxe4 and wins your knight on e4. "
            "The knight was already under attack before your move. "
            "Better was Nc5, moving the knight to a safe square.",
        )

    def test_stalemate(self) -> None:
        row = {
            "fen": "7k/8/6K1/8/8/8/8/5Q2 w - - 0 1", "your_move_uci": "f1f7", "pv_uci": "f1f8",
            "category": "missed_mate", "eval_before_cp": 99_999, "eval_after_cp": 0,
        }
        self.assertIn("stalemate", notes.note(row))

    def test_missing_or_broken_lines_say_less(self) -> None:
        self.assertEqual(notes.note({}), notes.verdict({}))
        row = {"fen": chess.STARTING_FEN, "your_move_uci": "g2g4", "pv_uci": "zz", "reply_uci": "a1a8"}
        text = notes.note(row)
        self.assertIn("g4", text)
        self.assertNotIn("wins", text)

    def test_illegal_line_is_cut_at_the_first_bad_move(self) -> None:
        row = {"fen": chess.STARTING_FEN, "your_move_uci": "e2e4", "pv_uci": "d2d4 d2d4 g8f6"}
        self.assertEqual(notes.facts(row)["better_line"], "d4")

    def test_punishment_does_not_name_the_right_move(self) -> None:
        board = chess.Board("3rk3/8/8/8/8/8/8/3QK3 w - - 0 1")
        reply = [chess.Move.from_uci("d8d2"), chess.Move.from_uci("e1d2")]
        text = notes.punishment(board, chess.Move.from_uci("d1d2"), reply, -900)
        self.assertEqual(text, "This lets Black win your queen on d2 for a rook.")
        self.assertEqual(notes.punishment(board, chess.Move.from_uci("e1f1"), [], 0), "")


class ConceptTests(unittest.TestCase):
    def test_every_category_has_a_note_and_a_concept(self) -> None:
        self.assertEqual(set(CATEGORY_CONCEPTS), set(CATEGORIES))


if __name__ == "__main__":
    unittest.main()
