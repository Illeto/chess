"""Adding a player and updating, with downloads and the engine replaced by stand-ins."""

import io
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import chess.pgn

from blab import analysis, openings, pipeline, sources
from blab.errors import UserFacingError
from blab.models import AnalysisSettings, GameSource
from blab.sources import FetchResult
from tests.test_library import LibraryCase

SAMPLE = Path(__file__).parent / "fixtures" / "sample_games.pgn"
SETTINGS = AnalysisSettings(username="sample_player", engine_path=Path("none"))


def game(number: int, link: str = "", moves: str = "1. e4 e5 2. Nf3 Nc6") -> GameSource:
    pgn = chess.pgn.read_game(io.StringIO(moves))
    pgn.headers.update(
        {"White": "Sample_Player", "Black": f"rival{number}", "Date": f"2026.02.{number:02}"}
    )
    url = link or f"https://www.chess.com/game/live/{number}"
    pgn.headers["Link"] = url
    raw = {"url": url, "end_time": 1_770_000_000 + number * 86400, "time_class": "rapid"}
    return GameSource(game=pgn, raw_game=raw, site="chesscom")


def describe(settings, games, progress_cb=None, on_game=None, should_stop=None):
    """run_analysis without an engine: every game is fine and has no mistakes."""
    results = []
    for source in games:
        if should_stop and should_stop():
            break
        result = analysis._describe_game(source, settings)
        result.moves_analyzed = 10
        results.append(result)
        on_game(result)
    return results


class PipelineCase(LibraryCase):
    def setUp(self) -> None:
        super().setUp()
        self.site_games = [game(n) for n in range(5, 0, -1)]
        self.fetches = []
        self.repeat_calls = []

        def fetch(site, username, max_games, time_class=None, months=None, since=None,
                  until=None, newest_first=True, skip_keys=frozenset()):
            self.fetches.append(max_games)
            window = self.site_games[:max_games]
            new = [s for s in window if sources.game_key(s) not in skip_keys]
            return FetchResult(new, 0, len(window) - len(new), "Sample_Player")

        def find_repeats(games, username, engine, should_stop=None):
            self.repeat_calls.append(list(games))
            return []

        for target, name, stand_in in (
            (sources, "fetch_games", fetch),
            (analysis, "run_analysis", describe),
            (analysis, "open_engine", lambda settings: mock.Mock()),
            (openings, "find_repeats", find_repeats),
        ):
            patch = mock.patch.object(target, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def update(self, **options) -> pipeline.Update:
        return pipeline.update_player(self.lib, "chesscom", "sample_player", SETTINGS, **options)


class UpdateTests(PipelineCase):
    def test_only_new_games_are_analysed(self) -> None:
        first = self.update(max_games=3)
        self.assertEqual((first.new_games, first.already_known), (3, 0))
        self.assertEqual(len(self.repeat_calls[0]), 5)  # recent games count for habits
        self.site_games.insert(0, game(6))
        second = self.update(max_games=3)
        self.assertEqual((second.new_games, second.already_known), (1, 2))
        third = self.update(max_games=3)
        self.assertEqual((third.new_games, third.already_known, third.repeats), (0, 3, None))
        self.assertEqual(len(self.repeat_calls), 2)  # nothing new, nothing to look for
        again = self.update(max_games=3, everything=True)
        self.assertEqual(again.new_games, 3)
        self.assertEqual(self.lib.stats(self.player)["games"], 4)

    def test_stopping_keeps_finished_games_and_old_repeats(self) -> None:
        done = []
        update = self.update(on_game=done.append, should_stop=lambda: len(done) >= 2)
        self.assertTrue(update.stopped)
        self.assertEqual(self.lib.stats(self.player)["games"], 2)
        self.assertEqual(self.repeat_calls, [])

    def test_a_failed_search_leaves_no_player(self) -> None:
        def fail(*_args, **_options):
            raise UserFacingError("no such player")

        with mock.patch.object(sources, "fetch_games", fail):
            with self.assertRaises(UserFacingError):
                pipeline.update_player(self.lib, "lichess", "typo", SETTINGS)
        self.assertIsNone(self.lib.find_player("lichess", "typo"))

    def test_one_game_under_two_addresses_is_stored_once(self) -> None:
        # Chess.com's PGN export and its own list disagree about a game's address.
        old = [game(n, f"https://www.chess.com/game/live/abc-{n}") for n in (1, 2)]
        self.update(games=FetchResult(old, display_name="Sample_Player"))
        update = self.update()
        self.assertEqual((update.new_games, update.already_known), (3, 2))
        self.assertEqual(self.lib.stats(self.player)["games"], 5)
        self.assertIn("https://www.chess.com/game/live/1", self.lib.known_game_keys(self.player))
        # And the other way round: the old export brings nothing new.
        self.assertEqual(self.update(games=FetchResult(old)).new_games, 0)

    def test_a_failed_game_is_replaced_under_its_new_address(self) -> None:
        broken = game(1, "https://www.chess.com/game/live/abc-1")
        result = analysis._describe_game(broken, SETTINGS)
        result.error = "engine crashed"
        self.lib.save_game(self.player, result)
        self.site_games = [game(1)]
        self.assertEqual(self.update().new_games, 1)
        stats = self.lib.stats(self.player)
        self.assertEqual((stats["games"], stats["games_failed"]), (1, 0))

    def test_same_game_twice_in_one_file(self) -> None:
        self.assertEqual(self.update(games=FetchResult([game(1), game(1)])).new_games, 1)

    def test_newest_games_of_a_file_and_time_control(self) -> None:
        loaded = sources.load_pgn(SAMPLE, "sample_player")
        update = self.update(games=loaded, max_games=2)
        self.assertEqual([a.game_date for a in update.analyses], ["2026-01-04", "2026-01-03"])
        with self.assertRaisesRegex(UserFacingError, "no blitz games"):
            self.update(games=loaded, time_class="blitz")


class OldRunTests(PipelineCase):
    def setUp(self) -> None:
        super().setUp()
        folder = self.home / "old"
        for name in ("sample_player_20260105_120000", "sample_player_20260106_120000", "notes"):
            (folder / "analysis" / name).mkdir(parents=True)
            shutil.copy(SAMPLE, folder / "analysis" / name / "raw_games.pgn")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder)

    def runs(self) -> list:
        # The checkout may have real old runs of its own; only ours matter here.
        return [r for r in pipeline.old_runs(self.lib) if r["username"] == "sample_player"]

    def test_import_and_then_nothing_is_new(self) -> None:
        runs = self.runs()
        self.assertEqual([r["date"] for r in runs], ["2026-01-06", "2026-01-05"])
        self.assertEqual([(r["games"], r["new_games"]) for r in runs], [(4, 4), (4, 4)])
        games = pipeline.old_run_games("sample_player", [r["path"] for r in runs])
        self.assertEqual(self.update(games=games, max_games=None).new_games, 4)
        self.assertEqual([r["new_games"] for r in self.runs()], [0, 0])

    def test_our_own_reports_are_not_old_runs(self) -> None:
        with mock.patch.dict(os.environ, {"BLAB_HOME": str(Path.cwd())}):
            self.assertEqual(self.runs(), [])


if __name__ == "__main__":
    unittest.main()
