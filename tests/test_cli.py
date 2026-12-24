import contextlib
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import chess
import chess.engine

import blunder_lab as cli
from blab import __version__, analysis, engine_install
from blab.errors import UserFacingError
from tests.test_library import LibraryCase, make_analysis, make_finding
from tests.test_pipeline import SAMPLE, PipelineCase

ROOT = Path(__file__).resolve().parent.parent
HAVE_ENGINE = shutil.which("stockfish") is not None or any(
    engine_install.find_local_engine(root) for root in engine_install.local_engine_roots()
)


def run(*args: str, typed: str = "") -> tuple:
    """(exit code, everything printed) of one command."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        with mock.patch("sys.stdin", io.StringIO(typed)):
            code = cli.main(list(args))
    return code, out.getvalue()


class ParserTests(unittest.TestCase):
    def test_no_arguments_opens_the_app(self) -> None:
        with mock.patch.object(cli, "gui_command") as gui:
            self.assertEqual(cli.main([]), 0)
        args = gui.call_args[0][0]
        self.assertEqual((args.host, args.port, args.no_open), ("127.0.0.1", 8000, False))

    def test_without_flask_one_plain_sentence(self) -> None:
        with mock.patch.dict(sys.modules, {"flask": None}):
            for name in [n for n in sys.modules if n == "web" or n.startswith("web.")]:
                del sys.modules[name]  # restored by patch.dict
            code, text = run("gui")
        self.assertEqual(code, 2)
        self.assertIn("requirements-web.txt", text)
        self.assertEqual(text.count("\n"), 1)

    def test_version_matches_the_package(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'^version = "(.*)"', pyproject, re.M).group(1), __version__)

    def test_board_is_drawn_from_the_players_side(self) -> None:
        white = cli.render_board(chess.Board()).splitlines()
        self.assertEqual((white[0], white[-1]), ("8 r n b q k b n r", "  a b c d e f g h"))
        black = cli.render_board(chess.Board(), chess.BLACK).splitlines()
        self.assertEqual((black[0], black[-1]), ("1 R N B K Q B N R", "  h g f e d c b a"))


class AnalyzeCommandTests(PipelineCase):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(engine_install, "resolve_engine", lambda explicit=None: Path("x"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_saves_to_the_library_and_writes_a_report(self) -> None:
        code, text = run("analyze", "--username", "sample_player", "--max-games", "2")
        self.assertEqual(code, 0, text)
        self.assertIn("2 new games analysed.", text)
        self.assertEqual(self.lib.stats(self.player)["games"], 2)
        self.assertEqual(len(list((self.home / "analysis").glob("*/report.md"))), 1)

        code, text = run("analyze", "--username", "sample_player", "--max-games", "2")
        self.assertIn("0 new games analysed. 2 games known already.", text)
        self.assertEqual(len(list((self.home / "analysis").iterdir())), 1)  # no empty folder

    def test_pgn_site_is_read_from_the_links(self) -> None:
        folder = self.home / "report"
        code, text = run(
            "analyze", "--username", "sample_player", "--pgn", str(SAMPLE), "--output-dir", str(folder)
        )
        self.assertEqual(code, 0, text)
        self.assertTrue((folder / "puzzles.csv").is_file())
        self.assertEqual(self.lib.stats(self.lib.find_player("pgn", "sample_player")["id"])["games"], 4)

    def test_ctrl_c_still_writes_the_report(self) -> None:
        def interrupted(settings, games, on_game, should_stop=None):
            on_game(analysis._describe_game(games[0], settings))
            raise KeyboardInterrupt

        with mock.patch.object(analysis, "run_analysis", interrupted):
            code, text = run("analyze", "--username", "sample_player")
        self.assertEqual(code, 130)
        self.assertIn("report.md", text)
        self.assertEqual(self.lib.stats(self.player)["games"], 1)

    def test_expected_failures_are_one_sentence(self) -> None:
        for args in (
            ["--username", "two words"],
            ["--username", "x_x", "--pgn", "/no/such/file.pgn"],
            ["--username", "x_x", "--pgn", str(SAMPLE), "--since", "2026-01"],
            ["--username", "x_x", "--mistake", "50"],
        ):
            with self.subTest(args=args):
                code, text = run("analyze", *args)
                self.assertEqual(code, 2)
                self.assertTrue(text.splitlines()[-1].startswith("Error: "), text)


class SolveCommandTests(LibraryCase):
    def setUp(self) -> None:
        super().setUp()
        self.lib.save_game(self.player, make_analysis("g1", [make_finding()]))

    def solve(self, typed: str, *args: str) -> str:
        code, text = run("solve", "--no-engine", "--size", "1", *args, typed=typed)
        self.assertEqual(code, 0, text)
        return text

    def test_a_clean_solve_is_recorded(self) -> None:
        text = self.solve("Qxf7\n")
        self.assertIn("The best move.", text)
        self.assertIn("Today: 1 of 1 done.", text)
        self.assertIn("1 of 1 right on the first try.", text)
        self.assertEqual([a["correct"] for a in self.lib.attempts(self.player)], [1])
        self.assertIn("done for today", self.solve(""))

    def test_a_missed_position_comes_back(self) -> None:
        text = self.solve("nonsense\nQh4\nhint\nQxf7#\nQxf7#\n")
        self.assertIn("not a legal move", text)
        self.assertIn("Try again", text)
        self.assertIn("Look at your queen on h5", text)
        self.assertIn("0 of 1 right on the first try.", text)
        self.assertEqual([a["correct"] for a in self.lib.attempts(self.player)], [1, 0])

    def test_skip_show_and_quit(self) -> None:
        self.assertNotIn("Qxf7", self.solve("skip\n"))
        self.assertEqual(self.lib.attempts(self.player), [])
        self.assertIn("Best was Qxf7#", self.solve("show\nquit\n"))

    def test_an_engine_crash_leaves_the_saved_move(self) -> None:
        path = self.home / "puzzles.csv"
        analysis.write_findings_csv([make_finding()], path)
        for more in ([], ["--puzzles", str(path)]):
            engine = mock.Mock(options={})
            engine.analyse.side_effect = chess.engine.EngineTerminatedError("gone")
            with self.subTest(more=more), mock.patch.object(
                engine_install, "resolve_engine", lambda explicit=None: Path("x")
            ), mock.patch.object(chess.engine.SimpleEngine, "popen_uci", return_value=engine):
                code, text = run("solve", "--size", "1", *more, typed="Qh4\nQxf7#\nquit\n")
            self.assertEqual(code, 0, text)
            self.assertIn("Qh4: Not the move we were looking for.", text)
            self.assertIn("Qxf7#: The best move.", text)

    def test_choosing_a_player(self) -> None:
        self.assertIn("Practice for sample_player", self.solve("quit\n", "--player", "SAMPLE_player"))
        code, text = run("solve", "--player", "nobody", "--no-engine")
        self.assertEqual(code, 2)
        self.assertIn("There is: sample_player.", text)

    def test_puzzle_file(self) -> None:
        path = self.home / "puzzles.csv"
        analysis.write_findings_csv([make_finding()], path)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("blunder,1\n")  # a cut-off line
        text = self.solve("Qh4\nQxf7#\n", "--puzzles", str(path))
        self.assertIn("Position 1 of 1", text)
        self.assertIn("0 of 1 right", text)
        self.assertEqual(self.lib.attempts(self.player), [])
        code, text = run("solve", "--no-engine", "--puzzles", str(self.home / "none.csv"))
        self.assertEqual(code, 2)


@unittest.skipUnless(HAVE_ENGINE, "Stockfish not available")
class WholeProgramTests(LibraryCase):
    def test_analyse_then_solve(self) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "ascii"}

        def program(*args: str, typed: str = "") -> str:
            done = subprocess.run(
                [sys.executable, str(ROOT / "blunder_lab.py"), *args],
                input=typed, env=env, capture_output=True, text=True, timeout=120, cwd=self.home,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

        text = program(
            "analyze", "--username", "sample_player", "--pgn", str(SAMPLE),
            "--depth", "6", "--verify-depth", "8", "--max-games", "1",
        )
        self.assertIn("1 new game analysed", text)
        self.assertIn("Practice for", program("solve", typed="hint\nshow\nskip\nquit\n"))


try:
    from web import server
except ImportError:
    server = None


@unittest.skipIf(server is None, "Flask (requirements-web.txt) not installed")
class ServerTests(LibraryCase):
    def test_busy_port_moves_on_and_browser_waits_for_the_server(self) -> None:
        answered = threading.Event()
        stop = []

        def browser(url: str) -> None:
            with urllib.request.urlopen(f"{url}/api/status", timeout=10) as response:
                if response.status == 200:
                    answered.set()
            stop[0].shutdown()

        make = server.make_server

        def remember(*args, **options):
            stop.append(make(*args, **options))
            return stop[0]

        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            out = io.StringIO()
            with mock.patch.object(server, "make_server", remember), mock.patch.object(
                server.webbrowser, "open", browser
            ), contextlib.redirect_stdout(out):
                self.assertTrue(server.run("127.0.0.1", port, 20))
        self.assertTrue(answered.is_set())
        self.assertIn(f"Port {port} is in use", out.getvalue())

    def test_no_free_port_and_wrong_address(self) -> None:
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            with self.assertRaisesRegex(UserFacingError, "in use"):
                server.find_port("127.0.0.1", busy.getsockname()[1], 1)
        with self.assertRaisesRegex(UserFacingError, "Cannot use the address"):
            server.find_port("192.0.2.1", 8000, 1)


if __name__ == "__main__":
    unittest.main()
