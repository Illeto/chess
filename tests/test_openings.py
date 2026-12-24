import io
import unittest

import chess
import chess.engine
import chess.pgn

from blab import openings
from blab.models import GameSource

# 1. e4 e5 2. Qh5 Nc6 3. Qxe5+ throws the queen away.
BAD_QUEEN = "1. e4 e5 2. Qh5 Nc6 3. Qxe5+ Nxe5"
# The same position through another move order.
TRANSPOSED = "1. e4 Nc6 2. Qh5 e5 3. Qxe5+ Nxe5"
SOUND = "1. e4 e5 2. Qh5 Nc6 3. Bc4 g6"


def source(moves: str, number: int, white="Sample_Player", black="opponent") -> GameSource:
    text = f'[White "{white}"]\n[Black "{black}"]\n[Date "2026.01.0{number}"]\n\n{moves} *\n'
    game = chess.pgn.read_game(io.StringIO(text))
    return GameSource(
        game=game, raw_game={"url": f"https://example.com/{number}", "end_time": number}
    )


class FakeEngine:
    """Scores a position by counting material, and always suggests ``best`` when legal."""

    def __init__(self, best="f1c4", offset=0) -> None:
        self.best, self.offset, self.searched = best, offset, []

    def analyse(self, board, limit, game=None):
        self.searched.append((board.epd(), limit.depth))
        values = {1: 100, 2: 300, 3: 300, 4: 500, 5: 900, 6: 0}
        cp = sum(
            values[p.piece_type] * (1 if p.color else -1) for p in board.piece_map().values()
        )
        # One ply of look-ahead, enough to see a queen that can be taken.
        takes = [
            values[board.piece_type_at(m.to_square) or 1]
            for m in board.legal_moves
            if board.is_capture(m) and not board.is_attacked_by(not board.turn, m.to_square)
        ]
        cp += (1 if board.turn else -1) * max(takes, default=0) + self.offset
        move = chess.Move.from_uci(self.best)
        pv = [move if move in board.legal_moves else next(iter(board.legal_moves))]
        return {"score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE), "pv": pv}


class FindRepeatsTests(unittest.TestCase):
    def games(self):
        return [source(BAD_QUEEN, 1), source(TRANSPOSED, 2), source(SOUND, 3)]

    def test_repeated_mistake_is_found_across_move_orders(self) -> None:
        engine = FakeEngine()
        found = openings.find_repeats(self.games(), "sample_player", engine)
        self.assertEqual(len(found), 1)
        repeat = found[0]
        self.assertEqual((repeat["move_san"], repeat["best_san"]), ("Qxe5+", "Bc4"))
        self.assertEqual((repeat["count"], repeat["times_reached"]), (2, 3))
        self.assertEqual(repeat["side"], "white")
        self.assertGreaterEqual(repeat["win_loss"], 10)
        self.assertEqual(
            [e["url"] for e in repeat["examples"]], ["https://example.com/2", "https://example.com/1"]
        )
        self.assertEqual(len(engine.searched), len(set(engine.searched)))  # nothing twice

    def test_filters(self) -> None:
        find = openings.find_repeats
        self.assertEqual(find(self.games()[:1], "sample_player", FakeEngine()), [])
        self.assertEqual(find(self.games(), "someone_else", FakeEngine()), [])
        self.assertEqual(find(self.games(), "sample_player", FakeEngine(), max_ply=4), [])
        self.assertEqual(find([self.games()[0]] * 3, "sample_player", FakeEngine()), [])

    def test_already_lost_position_is_skipped(self) -> None:
        engine = FakeEngine(offset=-700)
        self.assertEqual(openings.find_repeats(self.games(), "sample_player", engine), [])

    def test_a_move_that_keeps_the_game_level_is_no_habit_to_break(self) -> None:
        def judged(before, after):
            return {
                "win_loss": openings.scoring.win_loss(before, after),
                "eval_before_cp": before, "eval_after_cp": after,
            }

        costly = lambda *cps: openings._is_costly(judged(*cps), openings.MIN_LOSS)  # noqa: E731
        self.assertFalse(costly(98, 14))  # 7.5 points, but the game is still even
        self.assertFalse(costly(800, 500))  # still clearly winning
        self.assertTrue(costly(20, -150))
        self.assertFalse(openings._is_costly(None, 10))

    def test_stop(self) -> None:
        engine = FakeEngine()
        found = openings.find_repeats(
            self.games(), "sample_player", engine, should_stop=lambda: True
        )
        self.assertEqual((found, engine.searched), ([], []))


if __name__ == "__main__":
    unittest.main()
