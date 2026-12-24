import io
import json
import shutil
import threading
import unittest
from unittest import mock

import chess
import chess.engine
import chess.pgn

from blab import scoring, training
from blab.errors import UserFacingError
from blab.models import GameSource
from tests.test_library import (
    MATE_FEN,
    QUEEN_FEN,
    LibraryCase,
    make_analysis,
    make_finding,
    make_repeat,
)
from tests.test_scoring import FakeEngine as TableEngine
from tests.test_scoring import after

DAY = 86400.0
NOON = 1_767_268_800.0  # 2026-01-01 12:00 UTC: early enough and late enough in most zones
LADDER_FEN = "4k3/8/8/8/8/8/R7/1R2K3 w - - 0 1"
LADDER = "b1b7 e8f8 a2a8"  # two rooks, mate in two
TWO_MATES_FEN = "6k1/5ppp/8/8/8/8/8/RR4K1 w - - 0 1"
SECRETS = ("best", "line", "note", "habit", "url", "category", "theme", "h5f7", "Qxf7")


def puzzle(number: int, fen=LADDER_FEN, solution=LADDER, rating=800) -> dict:
    # Idle white pawns, away from the rooks, make each one a position of its own.
    board = chess.Board(fen)
    pawn = chess.Piece.from_symbol("P")
    board.set_piece_at(chess.square(2 + number % 6, 2 + number // 6 % 4), pawn)
    if number >= 24:
        board.set_piece_at(chess.H2, pawn)
    return {
        "puzzle_id": f"p{number}",
        "fen": board.fen(),
        "solution_uci": solution,
        "rating": rating,
        "themes": "mateIn2",
        "url": f"https://lichess.org/training/p{number}",
    }


class TrainingCase(LibraryCase):
    def setUp(self) -> None:
        super().setUp()
        self.puzzles = [puzzle(n) for n in range(1, 30)]
        self.queries = []

        def query(themes, limit, rating=None, exclude=frozenset(), db_path=None, seed=None):
            self.queries.append({"themes": themes, "rating": rating, "seed": seed})
            return [p for p in self.puzzles if p["puzzle_id"] not in exclude][:limit]

        patch = mock.patch.object(training.puzzledb, "query", query)
        patch.start()
        self.addCleanup(patch.stop)

    def own_card(self, finding=None, key="g1") -> int:
        finding = finding or make_finding()
        self.lib.save_game(self.player, make_analysis(key, [finding]))
        return next(
            c["id"] for c in self.lib.cards(self.player, source="own") if c["fen"] == finding.fen
        )

    def ladder_card(self) -> int:
        return self.own_card(
            make_finding(fen=LADDER_FEN, best="b1b7", played="e1e2", solution_uci=LADDER)
        )

    def lichess_card(self, fen=TWO_MATES_FEN, solution="a1a8") -> int:
        p = {**puzzle(1), "fen": fen, "solution_uci": solution}
        return self.lib.add_lichess_card(self.player, p, "missed_mate")

    def solve(self, card_id: int, now=NOON) -> dict:
        """One clean showing from start to end, with the stored moves."""
        training.position(self.lib, card_id, now=now)
        out = {}
        for step, uci in enumerate(self.lib.card(card_id)["solution_uci"].split()[::2]):
            out = training.answer(self.lib, card_id, uci, step, now=now)
        self.assertTrue(out["done"])
        return out

    def miss(self, card_id: int, now=NOON) -> None:  # type: ignore[override]
        training.position(self.lib, card_id, now=now)
        training.reveal(self.lib, card_id, now=now)


class PositionTests(TrainingCase):
    def test_nothing_gives_the_answer_away(self) -> None:
        card = self.own_card()
        queue = training.today(self.lib, self.player, now=NOON)
        shown = training.position(self.lib, card)
        self.assertEqual(shown["fen"], MATE_FEN)
        self.assertEqual((shown["side"], shown["step"], shown["moves_asked"]), ("white", 0, 1))
        self.assertEqual(shown["context"]["opponent"], "opponent")
        self.assertEqual(shown["context"]["date"], "2026.01.01")
        self.assertIn("h5f7", shown.pop("legal"))
        text = json.dumps([shown, queue])
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_the_opponents_last_move_is_told(self) -> None:
        game = chess.pgn.read_game(io.StringIO("1. e4 e5 2. f3 *"))
        board = game.next().next().board()
        finding = make_finding(fen=board.fen(), played="f2f3", best="g1f3", ply=3, solution_uci="g1f3")
        analysis = make_analysis("g1", [finding], source=GameSource(game=game, site="chesscom"))
        self.lib.save_game(self.player, analysis)
        (card,) = self.lib.cards(self.player, source="own")
        self.assertEqual(training.position(self.lib, card["id"])["context"]["last_move"], "e7e5")
        # A stored game that does not contain the position says nothing.
        other = training.position(self.lib, self.own_card(key="g2"))
        self.assertEqual(other["context"]["last_move"], "")

    def test_a_later_step_must_be_earned(self) -> None:
        card = self.ladder_card()
        for step in (1, 2, -1, "0", True, None):
            with self.assertRaises(UserFacingError):
                training.position(self.lib, card, step)
            with self.assertRaises(UserFacingError):
                training.answer(self.lib, card, "a2a8", step)
        with self.assertRaises(UserFacingError):
            training.hint(self.lib, card, 1)
        self.assertEqual(self.lib.attempts(self.player), [])
        with self.assertRaises(UserFacingError):
            training.position(self.lib, 999)


class AnswerTests(TrainingCase):
    def test_multi_step_solve(self) -> None:
        card = self.ladder_card()
        training.position(self.lib, card)
        first = training.answer(self.lib, card, "Rb7", 0)
        self.assertTrue(first["correct"])
        self.assertFalse(first["done"])
        self.assertEqual(first["reply"]["san"], "Kf8")
        self.assertEqual((first["next_step"], first["fen"]), (1, first["reply"]["fen"]))
        self.assertIn("a2a8", first["legal"])
        self.assertNotIn("line", first)
        self.assertFalse(first["recorded"])
        self.assertEqual(training.position(self.lib, card, 1)["fen"], first["fen"])
        last = training.answer(self.lib, card, "a2a8", 1)
        self.assertTrue(last["done"] and last["recorded"] and last["clean"])
        self.assertEqual(last["best_san"], "Ra8#")
        self.assertEqual([s["san"] for s in last["line"]], ["Rb7", "Kf8", "Ra8#"])
        self.assertEqual(last["line"][-1]["fen"], last["fen"])
        self.assertEqual(last["category"], "missed_tactic")
        self.assertTrue(last["note"] and last["url"])
        self.assertEqual(len(self.lib.attempts(self.player)), 1)

    def test_first_wrong_move_counts_and_reveals_nothing(self) -> None:
        card = self.own_card()
        training.position(self.lib, card)
        wrong = training.answer(self.lib, card, "h5h4")
        self.assertFalse(wrong["correct"] or wrong["done"])
        self.assertTrue(wrong["recorded"])
        self.assertIn("h5f7", wrong.pop("legal"))
        for secret in SECRETS:
            self.assertNotIn(secret, json.dumps(wrong))
        self.assertFalse(training.answer(self.lib, card, "h5g4")["recorded"])
        # Reloading the page in between does not turn the second try into a first one.
        training.position(self.lib, card)
        right = training.answer(self.lib, card, "h5f7", first_try=True)
        self.assertTrue(right["done"])
        self.assertFalse(right["clean"] or right["recorded"])
        attempts = self.lib.attempts(self.player)
        self.assertEqual([(a["correct"], a["reason"]) for a in attempts], [(0, "wrong")])

    def test_illegal_input_is_not_an_attempt(self) -> None:
        card = self.own_card()
        for text in ("e1e5", "Qz9", "", None, "0000"):
            with self.assertRaises(UserFacingError):
                training.answer(self.lib, card, text)
        self.assertEqual(self.lib.attempts(self.player), [])

    def test_hint_is_remembered_by_the_server(self) -> None:
        card = self.own_card()
        training.position(self.lib, card)
        hint = training.hint(self.lib, card)
        self.assertEqual((hint["square"], hint["piece"]), ("h5", "queen"))
        self.assertNotIn("f7", json.dumps(hint))
        training.position(self.lib, card)
        out = training.answer(self.lib, card, "h5f7", hinted=False)
        self.assertTrue(out["done"])
        self.assertFalse(out["clean"])
        self.assertEqual([a["correct"] for a in self.lib.attempts(self.player)], [0])

    def test_client_flags_can_only_make_it_worse(self) -> None:
        for flags in ({"hinted": True}, {"first_try": False}):
            with self.subTest(flags):
                card = self.own_card(key="g1")
                training.position(self.lib, card, again=True)
                out = training.answer(self.lib, card, "h5f7", **flags)
                self.assertTrue(out["done"])
                self.assertFalse(out["clean"])

    def test_reveal(self) -> None:
        card = self.ladder_card()
        training.position(self.lib, card)
        training.answer(self.lib, card, "b1b7", 0)
        shown = training.reveal(self.lib, card)
        self.assertEqual(shown["best_san"], "Ra8#")  # the move they are stuck on
        self.assertEqual(len(shown["line"]), 3)
        self.assertTrue(shown["recorded"])
        self.assertFalse(training.reveal(self.lib, card)["recorded"])
        self.assertFalse(training.answer(self.lib, card, "b1b7", 0)["recorded"])
        self.assertEqual(len(self.lib.attempts(self.player)), 1)

    def test_double_click_records_one_attempt(self) -> None:
        card = self.own_card()
        training.position(self.lib, card)
        out = []
        threads = [
            threading.Thread(target=lambda: out.append(training.answer(self.lib, card, "h5f7")))
            for _ in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(out), 6)
        self.assertEqual(sum(o["recorded"] for o in out), 1)
        self.assertEqual(len(self.lib.attempts(self.player)), 1)

    def test_own_card_accepts_an_equally_good_move(self) -> None:
        card = self.ladder_card()
        training.position(self.lib, card)
        good = scoring.Grade(True, "Also good.", 1.0)
        with mock.patch.object(training.scoring, "grade_move", return_value=good):
            out = training.answer(self.lib, card, "a2a7", 0)
        self.assertTrue(out["done"] and out["clean"])
        self.assertEqual((out["best_san"], out["verdict"]), ("Rb7", "Also good."))

    def test_refutation_is_playable(self) -> None:
        card = self.own_card()
        bad = scoring.Grade(False, "Loses the queen.", 60.0, "Nxh4", "d8h4")
        with mock.patch.object(training.scoring, "grade_move", return_value=bad):
            out = training.answer(self.lib, card, "h5h4")
        self.assertEqual(out["refutation"]["uci"], "d8h4")
        self.assertIsNone(chess.Board(out["refutation"]["fen"]).piece_at(chess.D8))

    def test_lichess_card_takes_the_stored_move_or_any_mate(self) -> None:
        card = self.lichess_card()
        training.position(self.lib, card)
        good = scoring.Grade(True, "Also good.", 0.0)
        with mock.patch.object(training.scoring, "grade_move", return_value=good):
            self.assertFalse(training.answer(self.lib, card, "g1f1")["correct"])
        out = training.answer(self.lib, card, "b1b8")
        self.assertTrue(out["done"])
        self.assertIn("lichess.org", out["url"])

    def test_repeat_card_explains_the_habit(self) -> None:
        self.lib.save_repeats(
            self.player, [make_repeat(eval_before_cp=20, eval_after_cp=-150)]
        )
        card = self.lib.cards(self.player)[0]["id"]
        self.assertEqual(training.position(self.lib, card)["context"]["times_reached"], 5)
        shown = training.reveal(self.lib, card)
        self.assertEqual(
            shown["note"],
            "You reached this position in 5 recent games and played f3 in 3 of them. "
            "That move takes you from about even to worse. e4 is better.",
        )
        self.assertEqual(shown["played_san"], "f3")


    def test_repeat_card_is_graded_loosely_except_for_the_habit(self) -> None:
        self.lib.save_repeats(self.player, [make_repeat()])  # f3 instead of e4
        card = self.lib.cards(self.player)[0]["id"]
        training.position(self.lib, card)
        # Both cost about 6 points: more than usual, less than a repeat card allows.
        table = {"e2e4": 40, "f2f3": -25, "g1f3": -25}
        engine = TableEngine({after(chess.STARTING_FEN, uci): (cp, []) for uci, cp in table.items()})
        self.assertFalse(training.answer(self.lib, card, "f2f3", engine=engine)["correct"])
        self.assertTrue(training.answer(self.lib, card, "g1f3", engine=engine)["correct"])

    def test_lichess_card_is_named_by_what_it_asks_for(self) -> None:
        """A checkmate filed under a hanging piece still gets a hint about checkmate."""
        p = {**puzzle(1), "themes": "hangingPiece mateIn1", "fen": TWO_MATES_FEN, "solution_uci": "a1a8"}
        card = self.lib.add_lichess_card(self.player, p, "hung_piece")
        training.position(self.lib, card)
        hint = training.hint(self.lib, card)
        self.assertEqual(
            hint["text"], "Look at your rook on a1. There is a forced checkmate."
        )
        self.assertEqual(hint["theme"], "")
        shown = training.reveal(self.lib, card)
        self.assertEqual((shown["category"], shown["category_label"]), ("missed_mate", "Checkmate"))
        self.assertEqual(self.lib.card(card)["category"], "hung_piece")  # the drill it is in

    def test_reload_of_a_second_look_keeps_the_hint(self) -> None:
        card = self.own_card()
        self.miss(card)
        training.position(self.lib, card, again=True, now=NOON + 1)
        training.hint(self.lib, card, now=NOON + 2)
        training.position(self.lib, card, again=True, now=NOON + 3)  # the page is reloaded
        out = training.answer(self.lib, card, "h5f7", now=NOON + 4)
        self.assertTrue(out["done"])
        self.assertFalse(out["clean"])

    def test_a_card_left_twice_gets_a_fresh_try_after_another_card(self) -> None:
        card, other = self.own_card(), self.lichess_card()
        self.miss(card)
        training.position(self.lib, card, again=True, now=NOON + 1)
        training.hint(self.lib, card, now=NOON + 2)
        self.solve(other, NOON + 3)
        training.position(self.lib, card, again=True, now=NOON + 4)
        self.assertTrue(training.answer(self.lib, card, "h5f7", now=NOON + 5)["clean"])


class ScheduleTests(TrainingCase):
    def test_same_day_repeats_do_not_advance(self) -> None:
        card = self.own_card()
        self.solve(card)
        first = self.lib.card(card)
        for minutes in (1, 2, 3):
            self.solve(card, NOON + 60 * minutes)
        after = self.lib.card(card)
        for name in ("reps", "interval_days", "due", "correct_days", "ease"):
            self.assertEqual(after[name], first[name], name)
        self.assertEqual((first["reps"], after["attempts"]), (1, 4))
        self.assertEqual([a["advanced"] for a in self.lib.attempts(self.player)], [0, 0, 0, 1])

    def test_due_again_next_morning(self) -> None:
        card = self.own_card()
        self.solve(card, NOON)
        due = self.lib.card(card)["due"]
        self.assertGreater(due, NOON)
        self.assertLess(due, NOON + DAY)

    def test_mastered_after_three_days(self) -> None:
        card = self.own_card()
        now = NOON
        for expected in (0, 0, 1):
            self.solve(card, now)
            progress = training.category_progress(self.lib, self.player, now)["missed_tactic"]
            self.assertEqual(progress["mastered"], expected)
            now = max(now, self.lib.card(card)["due"]) + DAY / 2
        self.miss(card, now)
        progress = training.category_progress(self.lib, self.player, now)["missed_tactic"]
        self.assertEqual((progress["mastered"], progress["seen"], progress["total"]), (0, 1, 1))

    def test_miss_is_due_in_ten_minutes(self) -> None:
        card = self.own_card()
        self.solve(card, NOON)
        self.miss(card, NOON + DAY)
        row = self.lib.card(card)
        self.assertEqual((row["due"], row["reps"]), (NOON + DAY + 600, 0))
        progress = training.category_progress(self.lib, self.player, NOON + DAY + 601)
        self.assertEqual(progress["missed_tactic"]["due"], 1)

    def test_old_missed_showing_ends_when_due_again(self) -> None:
        card = self.own_card()
        training.position(self.lib, card, now=NOON)
        training.answer(self.lib, card, "h5h4", now=NOON)
        self.assertTrue(self.solve(card, NOON + DAY)["clean"])


class TodayTests(TrainingCase):
    def ids(self, now=NOON, **kwargs):
        return [c["id"] for c in training.today(self.lib, self.player, now=now, **kwargs)]

    def add_own(self, count: int, category="hung_piece", first=0, win_loss=20.0) -> list:
        fens = [puzzle(n + first)["fen"] for n in range(count)]
        findings = [
            make_finding(
                fen=fen,
                best="a2a1",
                played="b1a1",
                ply=2 * i + 1,
                category=category,
                win_loss=win_loss,
            )
            for i, fen in enumerate(fens)
        ]
        self.lib.save_game(self.player, make_analysis(f"{category}{first}", findings))
        return [c["id"] for c in self.lib.cards(self.player, category=category, source="own")]

    def test_reload_gives_the_same_queue(self) -> None:
        self.add_own(3)
        first = self.ids()
        self.assertEqual(len(first), 10)
        self.assertEqual(self.ids(NOON + 60), first)
        queries = len(self.queries)
        self.ids(NOON + 90)
        self.assertEqual(len(self.queries), queries)
        self.solve(first[0], NOON + 100)
        self.assertEqual(self.ids(NOON + 120), first[1:])

    def test_missed_cards_come_back_at_the_end(self) -> None:
        first = self.ids(size=4)
        self.miss(first[0], NOON + 1)
        self.miss(first[1], NOON + 2)
        cards = training.today(self.lib, self.player, size=4, now=NOON + 3)
        self.assertEqual([c["id"] for c in cards], [first[2], first[3], first[0], first[1]])
        self.assertEqual([c["state"] for c in cards], ["new", "new", "again", "again"])
        self.solve(first[0], NOON + 4)
        self.assertNotIn(first[0], self.ids(NOON + 5, size=4))
        self.assertEqual(
            training.today_summary(self.lib, self.player, now=NOON + 5),
            {"total": 4, "done": 1, "remaining": 3},
        )

    def test_hopeless_card_waits_for_another_day(self) -> None:
        card = self.ids(size=1)[0]
        for i in range(training.MAX_MISSES_PER_DAY):
            self.assertEqual(self.ids(NOON + i, size=1), [card])
            self.miss(card, NOON + i)
        self.assertEqual(self.ids(NOON + 10, size=1), [])
        # More practice does not bring it back either, although it is due again.
        self.assertNotIn(card, self.ids(NOON + 720, size=1, extra=True))
        self.assertIn(card, self.ids(NOON + DAY, size=1))

    def test_order(self) -> None:
        quiet = self.add_own(2, "positional_other", 0, win_loss=90.0)
        small = self.add_own(1, "allowed_fork", 5, win_loss=11.0)
        big = self.add_own(2, "hung_piece", 10, win_loss=30.0)
        self.lib.save_repeats(self.player, [make_repeat()])
        repeat = [c["id"] for c in self.lib.cards(self.player, source="repeat")]
        due = small[0]
        self.miss(due, NOON - DAY)
        got = self.ids()
        self.assertEqual(got[:4], [due, *repeat, *big])
        self.assertEqual(got[4:6], quiet)
        self.assertEqual(len(got), 10)

    def test_new_positions_mix_the_three_biggest_weaknesses(self) -> None:
        kinds = {
            "hung_piece": 90.0,
            "allowed_fork": 250.0,
            "missed_mate": 40.0,
            "dropped_pawn": 20.0,
            "positional_other": 99.0,
        }
        own = {}
        for i, (category, loss) in enumerate(kinds.items()):
            for card in self.add_own(1 if category == "allowed_fork" else 5, category, 5 * i, win_loss=loss):
                own[card] = category
        got = [own[card] for card in self.ids(size=22)[:21]]
        self.assertEqual(
            got[:8],
            # The fork runs out after one, so the next weaknesses move up.
            ["hung_piece", "allowed_fork", "hung_piece", "missed_mate",
             "hung_piece", "missed_mate", "hung_piece", "dropped_pawn"],
        )
        self.assertEqual(set(got[-5:]), {"positional_other"})
        self.assertEqual(sorted(got), sorted(own.values()))

    def test_category_drill(self) -> None:
        own = self.add_own(2, "hung_piece")
        self.add_own(1, "allowed_fork", 5)
        got = self.ids(category="hung_piece", size=5)
        self.assertEqual(got[:2], own)
        self.assertEqual({self.lib.card(c)["category"] for c in got}, {"hung_piece"})

    def test_extra_goes_on(self) -> None:
        first = self.ids(size=2)
        for card in first:
            self.solve(card)
        self.assertEqual(self.ids(size=2), [])
        more = self.ids(size=2, extra=True)
        self.assertEqual(len(more), 2)
        self.assertFalse(set(more) & set(first))

    def test_unstarted_queue_follows_a_running_analysis(self) -> None:
        self.assertEqual(len(self.ids()), 10)  # opened before any game was analysed
        own = self.add_own(3, first=20)
        self.assertEqual(self.ids()[:3], own)
        self.solve(own[0])
        later = self.ids()
        self.add_own(2, "allowed_fork", 25)
        self.assertEqual(self.ids(), later)  # started: no more changes

    def test_next_day_starts_with_due_cards(self) -> None:
        first = self.ids(size=3)
        for card in first:
            self.solve(card)
        self.assertEqual(sorted(self.ids(NOON + DAY, size=3)), sorted(first))

    def test_no_puzzles_at_all(self) -> None:
        self.puzzles = []
        self.assertEqual(self.ids(), [])

    def test_lichess_level_follows_results(self) -> None:
        self.lib.save_game(self.player, make_analysis(user_rating=720))
        first = self.ids(size=5)
        self.assertEqual({q["rating"] for q in self.queries}, {720})
        for card in first:
            self.solve(card)
        up = training.lichess_level(self.lib, self.player)
        self.assertGreater(up, 800)
        for card in self.ids(size=5, extra=True):
            self.miss(card)
        self.assertLess(training.lichess_level(self.lib, self.player), up)
        balance = training.LEVEL_DOWN / (training.LEVEL_UP + training.LEVEL_DOWN)
        self.assertTrue(0.75 <= balance <= 0.80)

    def test_far_too_hard_puzzles_are_left_out(self) -> None:
        self.puzzles = [puzzle(1, rating=2300), puzzle(2, rating=900)]
        got = self.ids()
        self.assertEqual([self.lib.card(c)["rating"] for c in got], [900])

    def test_practice_shows_in_stats(self) -> None:
        for day in (0, 1):
            self.solve(self.ids(NOON + day * DAY)[0], NOON + day * DAY)
        stats = self.lib.stats(self.player, NOON + DAY)
        self.assertEqual((stats["streak_days"], stats["attempts_today"]), (2, 1))


class StarterPackTests(LibraryCase):
    """With the real puzzle pack: a player without any analysed game can still practise."""

    def test_whole_session(self) -> None:
        queue = training.today(self.lib, self.player, now=NOON)
        self.assertEqual(len(queue), 10)
        for item in queue:
            shown = training.position(self.lib, item["id"], now=NOON)
            solution = self.lib.card(item["id"])["solution_uci"].split()
            self.assertEqual(shown["moves_asked"], (len(solution) + 1) // 2)
            for step in range(shown["moves_asked"]):
                out = training.answer(self.lib, item["id"], solution[2 * step], step, now=NOON)
                self.assertTrue(out["correct"])
            self.assertTrue(out["done"] and out["clean"])
        self.assertEqual(training.today(self.lib, self.player, now=NOON), [])


class FakeEngine:
    """Always sees ``evals`` (from White's side) in turn and answers with the first legal move."""

    def __init__(self, evals=(), default=900) -> None:
        self.evals, self.default = list(evals), default

    def analyse(self, board, limit, game=None):
        cp = self.evals.pop(0) if self.evals else self.default
        return {"score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE), "pv": []}

    def play(self, board, limit, game=None):
        move = min(board.legal_moves, key=lambda m: m.uci())
        return chess.engine.PlayResult(move, None)


class PlayoutTests(TrainingCase):
    fen = "4k3/8/8/8/8/8/3PPPPP/3QK3 w - - 0 1"

    def setUp(self) -> None:
        super().setUp()
        self.save(self.fen)
        self.id = training.list_playouts(self.lib, self.player)[0]["id"]

    def save(self, fen) -> None:
        self.lib.save_game(
            self.player,
            make_analysis(result="loss", let_slip_fen=fen, let_slip_eval_cp=900, let_slip_ply=40),
        )

    def move(self, uci, history, engine=None):
        return training.playout_move(self.lib, self.id, uci, history, engine or FakeEngine())

    def test_held_for_ten_moves_is_a_win(self) -> None:
        training.start_playout(self.lib, self.id)
        history = []
        for i, pawn in enumerate("defghdefgh"):  # pawn moves, so nothing repeats
            out = self.move(f"{pawn}{2 + i // 5}{pawn}{3 + i // 5}", history)
            history = out["history"]
            self.assertEqual(out["finished"], i == 9)
        self.assertTrue(out["held"])
        self.assertEqual(out["message"], "You are clearly winning now. Well played.")
        row = training.get_playout(self.lib, self.id)
        self.assertEqual((row["status"], row["tries"], row["wins"]), ("won", 1, 1))

    def test_history_is_checked(self) -> None:
        first = self.move("d2d4", [])
        self.assertEqual(training.get_playout(self.lib, self.id)["history"], first["history"])
        for bad in (["d2d4"], ["d2d4", "a1a1"], ["e2e4", first["history"][1]], ["x"]):
            with self.assertRaises(UserFacingError):
                self.move("e2e4", bad)
        with self.assertRaises(UserFacingError):
            self.move("e1e5", first["history"])

    def test_one_take_back(self) -> None:
        out = self.move("d2d4", [], FakeEngine([900, -200]))
        self.assertTrue(out["big_drop"] and out["can_take_back"])
        self.assertIn("take it back", out["message"])
        again = self.move("e2e4", [])
        self.assertEqual(again["your_san"], "e4")
        self.assertFalse(again["can_take_back"])
        with self.assertRaises(UserFacingError):
            self.move("d2d4", [])

    def test_stalemate_can_be_taken_back(self) -> None:
        self.move("d2d4", [])  # a new start position drops the half-played try
        self.save("k7/8/1K6/8/8/8/8/2Q5 w - - 0 1")
        self.assertEqual(training.get_playout(self.lib, self.id)["history"], [])
        out = self.move("c1c7", [])
        self.assertEqual((out["status"], out["reply"]), ("drawn", None))
        self.assertTrue(out["big_drop"] and out["finished"] and out["can_take_back"])
        out = self.move("c1c8", [])
        self.assertEqual((out["status"], out["result"]), ("won", "won"))
        with self.assertRaises(UserFacingError):
            self.move("c1c8", [])
        training.start_playout(self.lib, self.id)
        self.assertEqual(training.give_up_playout(self.lib, self.id)["status"], "given_up")

    def test_no_playout_for_a_won_game(self) -> None:
        self.lib.save_game(self.player, make_analysis("won"))
        self.assertEqual(len(training.list_playouts(self.lib, self.player)), 1)


ENGINE = shutil.which("stockfish") or shutil.which("stockfish", path="/usr/games")


@unittest.skipUnless(ENGINE, "needs Stockfish")
class EngineTests(TrainingCase):
    def setUp(self) -> None:
        super().setUp()
        self.engine = chess.engine.SimpleEngine.popen_uci(ENGINE)
        self.addCleanup(self.engine.quit)
        self.limit = chess.engine.Limit(depth=10)

    def test_alternatives_and_refutation(self) -> None:
        card = self.own_card(
            make_finding(fen=QUEEN_FEN, best="e3d5", played="e1e2", category="missed_free_capture")
        )
        training.position(self.lib, card)
        wrong = training.answer(
            self.lib, card, "e3f1", engine=self.engine, limit=self.limit, now=NOON
        )
        self.assertFalse(wrong["correct"])
        self.assertTrue(wrong["refutation"]["san"])
        ladder = self.own_card(
            make_finding(fen=LADDER_FEN, best="b1b7", played="e1e2", solution_uci=LADDER), "g2"
        )
        training.position(self.lib, ladder)
        out = training.answer(self.lib, ladder, "a2a7", engine=self.engine, limit=self.limit)
        self.assertTrue(out["done"] and out["clean"], out["verdict"])

    def test_playout(self) -> None:
        self.lib.save_game(
            self.player,
            make_analysis(result="draw", let_slip_fen="4k3/8/8/8/8/8/R7/1R2K3 w - - 0 1"),
        )
        playout = training.list_playouts(self.lib, self.player)[0]["id"]
        self.engine.configure({"Skill Level": 0})
        history = []
        for _ in range(3):
            fen = training.get_playout(self.lib, playout)["fen"]
            best = self.engine.analyse(chess.Board(fen), self.limit)["pv"][0].uci()
            out = training.playout_move(
                self.lib, playout, best, history, self.engine, self.limit
            )
            history = out["history"]
            self.assertFalse(out["big_drop"])
            if out["finished"]:
                break
        self.assertEqual(out["status"], "won")


if __name__ == "__main__":
    unittest.main()
