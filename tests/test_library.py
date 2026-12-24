import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import chess
import chess.pgn

from blab import library, training
from blab.errors import UserFacingError
from blab.library import Library
from blab.models import GameAnalysis, GameSource, MoveFinding
from tests.test_progress import make_old_store

# White: Qh5, Bc4 against a kingside that allows Qxf7#.
MATE_FEN = "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
# White takes a queen that nobody guards.
QUEEN_FEN = "4k3/8/8/3q4/8/4N3/8/4K3 w - - 0 30"


def make_finding(fen=MATE_FEN, best="h5f7", played="h5h4", ply=7, **changes) -> MoveFinding:
    board = chess.Board(fen)
    values = dict(
        kind="blunder",
        game_index=1,
        game_date="2026.01.01",
        time_class="rapid",
        url="https://example.com/game/1",
        white="sample_player",
        black="opponent",
        user_color="White",
        ply=ply,
        move_number=board.fullmove_number,
        fen=fen,
        your_move_san=board.san(chess.Move.from_uci(played)),
        your_move_uci=played,
        best_move_san=board.san(chess.Move.from_uci(best)),
        best_move_uci=best,
        eval_before_cp=500,
        eval_after_cp=0,
        eval_before="+5.00",
        eval_after="+0.00",
        win_before=86.0,
        win_after=50.0,
        win_loss=36.0,
        pv_san="",
        pv_uci=best,
        category="missed_tactic",
        phase="opening",
        puzzle_type="win",
        solution_uci=best,
    )
    values.update(changes)
    return MoveFinding(**values)


def make_analysis(key="g1", findings=(), played_at=1_767_300_000, **changes) -> GameAnalysis:
    game = chess.pgn.Game()
    game.headers.update({"White": "sample_player", "Black": "opponent", "Result": "1-0"})
    game.add_variation(chess.Move.from_uci("e2e4"))
    values = dict(
        source=GameSource(game=game, site="chesscom"),
        game_key=key,
        url=f"https://example.com/game/{key}",
        played_at=played_at,
        game_date="2026.01.01",
        time_class="rapid",
        user_color="White",
        opponent="opponent",
        result="win",
        termination="",
        user_rating=800,
        opponent_rating=810,
        eco="C20",
        opening="King's Pawn",
        moves_analyzed=20,
        total_win_loss=60.0,
        findings=list(findings),
    )
    values.update(changes)
    return GameAnalysis(**values)


def make_repeat(fen=chess.STARTING_FEN, move="f2f3", best="e2e4", **changes) -> dict:
    board = chess.Board(fen)
    values = dict(
        fen=fen,
        side="white",
        move_uci=move,
        move_san=board.san(chess.Move.from_uci(move)),
        best_uci=best,
        best_san=board.san(chess.Move.from_uci(best)),
        count=3,
        times_reached=5,
        win_loss=9.0,
        line_san="",
        line_uci=best,
        examples=[{"url": "https://example.com/game/1", "date": "2026.01.01", "opponent": "x"}],
    )
    values.update(changes)
    return values


class LibraryCase(unittest.TestCase):
    """A fresh library in a temporary app folder, cut off from the real one."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"BLAB_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BLAB_PROGRESS_DB", None)
        self.lib = Library()
        self.player = self.lib.ensure_player("chesscom", "sample_player")["id"]


class SchemaTests(LibraryCase):
    def test_reopening_keeps_data_and_newer_files_are_refused(self) -> None:
        self.assertEqual(self.lib.path, self.home / "library.db")
        self.assertEqual(Library().get_player(self.player)["username"], "sample_player")
        with self.lib.write() as con:
            con.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(UserFacingError, "newer version"):
            Library()

    def test_migration_runs_once_and_keeps_rows(self) -> None:
        added = ("ALTER TABLE players ADD COLUMN goal TEXT",)
        with mock.patch.object(library, "MIGRATIONS", library.MIGRATIONS + [added]):
            for _ in range(2):
                self.assertIn("goal", Library().get_player(self.player))

    def test_failed_migration_changes_nothing(self) -> None:
        broken = ("ALTER TABLE players ADD COLUMN goal TEXT", "NOT SQL")
        with mock.patch.object(library, "MIGRATIONS", library.MIGRATIONS + [broken]):
            with self.assertRaises(UserFacingError):
                Library()
        self.assertNotIn("goal", Library().get_player(self.player))

    def test_not_a_library_file(self) -> None:
        path = self.home / "other.db"
        path.write_text("hello, this is not a database file" * 40, encoding="utf-8")
        with self.assertRaises(UserFacingError):
            Library(path)

    def test_readers_and_writers_in_many_threads(self) -> None:
        errors = []

        def work(n: int) -> None:
            try:
                for i in range(5):
                    self.lib.save_game(self.player, make_analysis(f"g{n}-{i}", [make_finding()]))
                    self.lib.findings(self.player)
                    self.lib.stats(self.player)
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.lib.stats(self.player)["games"], 30)
        self.assertEqual(len(self.lib.cards(self.player)), 1)


class PlayerTests(LibraryCase):
    def test_letter_case_and_sites(self) -> None:
        self.assertEqual(self.lib.ensure_player("chesscom", " Sample_Player ")["id"], self.player)
        self.assertNotEqual(self.lib.ensure_player("lichess", "sample_player")["id"], self.player)
        self.assertEqual(len(self.lib.players()), 2)
        renamed = self.lib.ensure_player("chesscom", "sample_player", "Sample_Player")
        self.assertEqual(renamed["display"], "Sample_Player")
        with self.assertRaises(UserFacingError):
            self.lib.ensure_player("elsewhere", "x")

    def test_remove_player_removes_everything(self) -> None:
        self.lib.save_game(
            self.player,
            make_analysis(findings=[make_finding()], let_slip_fen=QUEEN_FEN, let_slip_ply=9),
        )
        self.lib.save_repeats(self.player, [make_repeat()])
        self.lib.remove_player(self.player)
        self.assertEqual(self.lib.players(), [])
        with self.lib.read() as con:
            for table in ("games", "findings", "cards", "repeats", "playouts"):
                self.assertEqual(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)


    def test_ids_of_removed_things_are_not_used_again(self) -> None:
        def everything() -> tuple:
            player = self.lib.ensure_player("pgn", "someone")["id"]
            self.lib.save_game(player, make_analysis(findings=[make_finding()]))
            return player, self.lib.cards(player)[0]["id"], self.lib.findings(player)[0]["id"]

        first = everything()
        self.lib.remove_player(first[0])
        with self.assertRaises(sqlite3.IntegrityError):  # an analysis that was still running
            self.lib.save_game(first[0], make_analysis("late"))
        for old, new in zip(first, everything()):
            self.assertGreater(new, old)


class SaveGameTests(LibraryCase):
    def practise(self, card_id: int) -> None:
        with self.lib.write() as con:
            con.execute(
                "UPDATE cards SET attempts = 2, correct = 2, reps = 2, interval_days = 6, "
                "due = 9e9 WHERE id = ?",
                (card_id,),
            )

    def test_saving_twice_changes_nothing(self) -> None:
        analysis = make_analysis(findings=[make_finding()])
        first = self.lib.save_game(self.player, analysis)
        finding = self.lib.findings(self.player)[0]
        self.assertEqual(self.lib.save_game(self.player, analysis), first)
        self.assertEqual(self.lib.findings(self.player), [finding])
        self.assertEqual(len(self.lib.games(self.player)), 1)
        self.assertEqual(len(self.lib.cards(self.player)), 1)

    def test_findings_round_trip(self) -> None:
        finding = make_finding(seconds_spent=2.5)
        game_id = self.lib.save_game(self.player, make_analysis(findings=[finding]))
        row = self.lib.findings(self.player)[0]
        for name in library.FINDING_FIELDS:
            self.assertEqual(row[name], getattr(finding, name), name)
        self.assertEqual((row["game_id"], row["result"]), (game_id, "win"))
        self.assertEqual(row["card_id"], self.lib.cards(self.player)[0]["id"])
        self.assertEqual(self.lib.finding(row["id"]), row)
        self.assertIsNone(self.lib.finding(999))

    def test_new_best_move_keeps_history_and_ids(self) -> None:
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        card = self.lib.cards(self.player)[0]
        self.practise(card["id"])
        changed = make_finding(best="c4f7", solution_uci="c4f7 e8e7 h5e5")
        self.lib.save_game(self.player, make_analysis(findings=[changed]))
        after = self.lib.cards(self.player)[0]
        self.assertEqual(after["id"], card["id"])
        self.assertEqual((after["best_uci"], after["reps"], after["due"]), ("c4f7", 2, 9e9))
        self.assertEqual(after["solution_uci"], "c4f7 e8e7 h5e5")

    def test_same_position_in_two_games_is_one_card(self) -> None:
        later = MATE_FEN.replace(" 4 4", " 6 9")
        self.lib.save_game(self.player, make_analysis("new", [make_finding(fen=later)], 200))
        self.lib.save_game(self.player, make_analysis("old", [make_finding()], 100))
        cards = self.lib.cards(self.player)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["fen"], later)  # the newest game is the one shown

    def test_position_no_longer_flagged(self) -> None:
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        self.lib.save_game(self.player, make_analysis())
        self.assertEqual(self.lib.cards(self.player, active_only=False), [])

        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        card = self.lib.cards(self.player)[0]
        self.practise(card["id"])
        self.lib.save_game(self.player, make_analysis())
        self.assertEqual(self.lib.cards(self.player), [])  # set aside ...
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        self.assertEqual(self.lib.cards(self.player)[0]["reps"], 2)  # ... not forgotten

    def test_findings_without_a_puzzle_make_no_card(self) -> None:
        self.lib.save_game(self.player, make_analysis(findings=[make_finding(puzzle_type="")]))
        self.assertEqual(len(self.lib.findings(self.player)), 1)
        self.assertEqual(self.lib.cards(self.player), [])

    def test_failed_analysis(self) -> None:
        self.lib.save_game(self.player, make_analysis("bad", error="engine stopped"))
        self.assertEqual(self.lib.known_game_keys(self.player), set())  # will be tried again
        self.assertEqual(self.lib.stats(self.player)["games_failed"], 1)
        self.lib.save_game(self.player, make_analysis("good", [make_finding()]))
        self.lib.save_game(self.player, make_analysis("good", error="engine stopped"))
        self.assertEqual(self.lib.known_game_keys(self.player), {"good"})
        self.assertEqual(len(self.lib.findings(self.player)), 1)

    def test_versions(self) -> None:
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        with mock.patch.object(library, "ANALYSIS_VERSION", 99):
            self.assertEqual(self.lib.known_game_keys(self.player), set())
            self.lib.save_game(self.player, make_analysis())
        self.assertEqual(self.lib.findings(self.player), [])
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))  # older again
        self.assertEqual(self.lib.findings(self.player), [])

    def test_filters_and_order(self) -> None:
        self.lib.save_game(
            self.player,
            make_analysis(
                "old",
                [
                    make_finding(ply=9, kind="inaccuracy", win_loss=6.0, category="hung_piece"),
                    make_finding(ply=7),
                ],
                100,
            ),
        )
        newest = self.lib.save_game(self.player, make_analysis("new", [make_finding(ply=3)], 200))
        rows = self.lib.findings(self.player)
        self.assertEqual([r["ply"] for r in rows], [3, 7, 9])
        self.assertEqual(len(self.lib.findings(self.player, category="hung_piece")), 1)
        self.assertEqual(len(self.lib.findings(self.player, kind="blunder")), 2)
        self.assertEqual(len(self.lib.findings(self.player, study_only=True)), 2)
        self.assertEqual(len(self.lib.findings(self.player, game_id=newest)), 1)
        games = self.lib.games(self.player)
        self.assertEqual([g["game_key"] for g in games], ["new", "old"])
        self.assertEqual((games[1]["blunders"], games[1]["inaccuracies"]), (1, 1))
        self.assertEqual(len(self.lib.games(self.player, limit=1, offset=1)), 1)
        self.assertNotIn("pgn", games[0])
        self.assertIn("1. e4", self.lib.game(newest)["pgn"])

    def test_stored_sources(self) -> None:
        self.lib.save_game(self.player, make_analysis())
        source = self.lib.stored_sources(self.player)[0]
        self.assertEqual(source.raw_game["url"], "https://example.com/game/g1")
        self.assertEqual([m.uci() for m in source.game.mainline_moves()], ["e2e4"])


class OldStoreTests(LibraryCase):
    def test_history_is_carried_over_once(self) -> None:
        make_old_store(
            self.home / "progress.db", [("Sample_Player", MATE_FEN, "h5f7", 2, 6.0, 5000.0, 3)]
        )
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        card = self.lib.cards(self.player)[0]
        self.assertEqual(
            (card["reps"], card["interval_days"], card["due"], card["attempts"]),
            (2, 6.0, 5000.0, 3),
        )
        with self.lib.write() as con:
            con.execute("UPDATE cards SET reps = 5, attempts = 6")
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        self.assertEqual(self.lib.cards(self.player)[0]["reps"], 5)


class RepeatTests(LibraryCase):
    def test_top_five_become_cards(self) -> None:
        moves = ["f2f3", "g2g4", "h2h4", "a2a4", "b1a3", "g1h3"]
        fens = []
        board = chess.Board()
        for uci in moves:
            fens.append(board.fen())
            board.push_uci(uci)
            board.push(next(iter(board.legal_moves)))
        repeats = [
            make_repeat(fen=f, move=m, best="e2e4" if i == 0 else m)
            for i, (f, m) in enumerate(zip(fens, moves))
        ]
        self.lib.save_repeats(self.player, repeats)
        self.assertEqual(len(self.lib.repeats(self.player)), 6)
        self.assertEqual(len(self.lib.cards(self.player, source="repeat")), 5)
        kept = self.lib.repeats(self.player)[0]
        self.assertEqual(kept["move_san"], "f3")
        self.assertIsNotNone(kept["card_id"])
        self.lib.save_repeats(self.player, repeats[:1])
        self.assertEqual(self.lib.repeats(self.player)[0]["id"], kept["id"])
        self.assertEqual(len(self.lib.cards(self.player)), 1)

    def test_own_card_wins_over_repeat_at_the_same_position(self) -> None:
        self.lib.save_repeats(self.player, [make_repeat(fen=MATE_FEN, move="h5h4", best="c4f7")])
        repeat_card = self.lib.cards(self.player)[0]
        self.lib.save_game(self.player, make_analysis(findings=[make_finding()]))
        card = self.lib.cards(self.player)[0]
        self.assertEqual((card["id"], card["source"]), (repeat_card["id"], "own"))
        self.assertIsNotNone(card["repeat_id"])
        self.lib.save_game(self.player, make_analysis())
        self.assertEqual(self.lib.cards(self.player)[0]["source"], "repeat")


class NumbersTests(LibraryCase):
    def test_trend_counts_back_from_the_newest_game(self) -> None:
        for i in range(5):
            findings = [make_finding()] if i == 4 else []
            self.lib.save_game(
                self.player,
                make_analysis(f"g{i}", findings, 1000 + i, result="win" if i % 2 else "loss"),
            )
        self.lib.save_game(self.player, make_analysis("failed", error="x", played_at=9999))
        trend = self.lib.trend(self.player, bucket=2)
        self.assertEqual([b["games"] for b in trend], [1, 2, 2])
        self.assertEqual(trend[-1]["mistakes_per_100"], 2.5)  # 1 in 40 moves
        self.assertEqual(trend[-1]["avg_win_loss"], 3.0)
        self.assertEqual(trend[-1]["win_rate"], 0.5)
        self.assertEqual(trend[-1]["categories"], {"missed_tactic": 1})
        self.assertEqual(trend[0]["mistakes"], 0)
        self.assertEqual(self.lib.trend(self.player, time_class="blitz"), [])

    def test_games_with_only_a_date_are_ordered(self) -> None:
        for key, day in (("b", "2026.02.01"), ("a", "2026.01.01"), ("c", "????.??.??")):
            self.lib.save_game(self.player, make_analysis(key, played_at=0, game_date=day))
        self.assertEqual([g["game_key"] for g in self.lib.games(self.player)], ["b", "a", "c"])

    def test_practice_numbers_count_first_tries_of_shown_positions(self) -> None:
        self.lib.save_game(self.player, make_analysis("a", [make_finding()]))
        card = self.lib.cards(self.player)[0]["id"]
        puzzle = {"puzzle_id": "x", "fen": QUEEN_FEN, "solution_uci": "e3d5", "rating": 800}
        self.lib.add_lichess_card(self.player, puzzle, "missed_free_capture")
        training.reveal(self.lib, card)
        training.position(self.lib, card, again=True)
        self.assertTrue(training.answer(self.lib, card, "h5f7")["clean"])  # the second look
        stats = self.lib.stats(self.player)
        self.assertEqual(len(self.lib.attempts(self.player)), 2)
        self.assertEqual((stats["attempts"], stats["attempts_correct"]), (1, 0))
        self.assertEqual((stats["attempts_today"], stats["correct_today"]), (1, 0))
        self.assertEqual(stats["cards"]["total"], 1)  # the Lichess puzzle was never shown

    def test_stats(self) -> None:
        empty = self.lib.stats(self.player)
        self.assertEqual((empty["games"], empty["avg_win_loss"]), (0, None))
        self.assertIsNone(empty["winning_positions"]["rate"])
        self.lib.save_game(self.player, make_analysis("a", [make_finding()]))
        self.lib.save_game(
            self.player,
            make_analysis("b", result="loss", let_slip_fen=QUEEN_FEN, let_slip_ply=50),
        )
        stats = self.lib.stats(self.player)
        self.assertEqual(
            stats["winning_positions"], {"games": 2, "won": 1, "let_slip": 1, "rate": 0.5}
        )
        self.assertEqual(stats["by_phase"]["opening"]["mistakes"], 1)
        self.assertEqual(stats["findings"], {"inaccuracy": 0, "mistake": 0, "blunder": 1})

    def test_streak(self) -> None:
        days = {"2026-02-27", "2026-02-28", "2026-03-01"}
        self.assertEqual(library._streak(days, "2026-03-01"), 3)
        self.assertEqual(library._streak(days, "2026-03-02"), 3)
        self.assertEqual(library._streak(days, "2026-03-03"), 0)


class OnDemandCardTests(LibraryCase):
    def save(self, **changes) -> dict:
        self.lib.save_game(self.player, make_analysis("g1", [make_finding(**changes)]))
        return self.lib.findings(self.player)[0]

    def test_made_once_and_kept_by_a_new_analysis(self) -> None:
        finding = self.save(puzzle_type="", solution_uci="")
        self.assertIsNone(finding["card_id"])
        card = self.lib.card_for_finding(finding["id"])
        self.assertEqual(self.lib.card_for_finding(finding["id"]), card)
        self.assertEqual(self.lib.card(card)["solution_uci"], "h5f7")
        self.assertEqual(self.save(puzzle_type="", solution_uci="")["card_id"], card)
        # A second analysis that drops the mistake drops the card as well.
        self.lib.save_game(self.player, make_analysis("g1", []))
        self.assertIsNone(self.lib.card(card))

    def test_small_slips_have_nothing_to_practise(self) -> None:
        finding = self.save(kind="inaccuracy", win_loss=6.0, puzzle_type="")
        self.assertIsNone(self.lib.card_for_finding(finding["id"]))
        self.assertIsNone(self.lib.card_for_finding(999))


class GameListTests(LibraryCase):
    def test_filters_and_count(self) -> None:
        for n in range(4):
            self.lib.save_game(
                self.player,
                make_analysis(
                    f"g{n}",
                    opponent=f"Rival_{n}",
                    result="win" if n % 2 else "loss",
                    time_class="blitz" if n == 3 else "rapid",
                    user_color="Black" if n == 0 else "White",
                    opening="Italian Game" if n < 2 else "French Defense",
                ),
            )
        for filters, wanted in (
            ({}, 4),
            ({"result": "win"}, 2),
            ({"result": "win", "time_class": "rapid"}, 1),
            ({"user_color": "Black"}, 1),
            ({"search": "italian"}, 2),
            ({"search": "rival_3"}, 1),
            ({"search": "%"}, 0),
        ):
            with self.subTest(filters=filters):
                self.assertEqual(self.lib.count_games(self.player, **filters), wanted)
                self.assertEqual(len(self.lib.games(self.player, **filters)), wanted)


if __name__ == "__main__":
    unittest.main()
