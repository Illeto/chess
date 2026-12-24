#!/usr/bin/env python3
"""Command line for Blunder Lab. Without a command it opens the app in your browser."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

try:
    import chess

    from blab import __version__, analysis, engine_install, paths, pipeline
    from blab import puzzledb, scoring, sources, training
    from blab.errors import UserFacingError
    from blab.library import Library
    from blab.models import AnalysisSettings
    from web.engine_pool import SharedEngine, in_time
except ModuleNotFoundError as exc:
    if exc.name != "chess":
        raise
    raise SystemExit(
        "Blunder Lab needs a free chess package first: run "
        '"python3 -m pip install -r requirements.txt -r requirements-web.txt", or start it '
        "with the Start Blunder Lab file, which does this for you."
    ) from None

DEFAULT_PORT = 8000
PORTS_TO_TRY = 20
GRADE_LIMIT = in_time(training.DEFAULT_LIMIT)


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # player names a Windows console cannot show
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.command is None:
        args = parser.parse_args(["gui"])
    try:
        args.run(args)
    except UserFacingError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="blunder-lab",
        description="Turn your own chess games into short daily practice. "
        "Without a command, the app opens in your browser.",
    )
    parser.add_argument("--version", action="version", version=f"Blunder Lab {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    gui = commands.add_parser("gui", help="open the app in your browser (the default)")
    gui.set_defaults(run=gui_command)
    gui.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    gui.add_argument("--port", type=_port, default=DEFAULT_PORT, help=f"first port to try (default: {DEFAULT_PORT})")
    gui.add_argument("--no-open", action="store_true", help="do not open the browser")

    install = commands.add_parser("install-engine", help="download the Stockfish chess engine")
    install.set_defaults(run=install_engine_command)
    install.add_argument("--dest", type=Path, help="folder to install into (default: the Blunder Lab folder)")
    install.add_argument("--force", action="store_true", help="install again even if it is there")

    puzzles = commands.add_parser("install-puzzles", help="download many more Lichess puzzles (about 300 MB)")
    puzzles.set_defaults(run=install_puzzles_command)
    puzzles.add_argument("--max-rating", type=_positive, default=puzzledb.DEFAULT_MAX_RATING, help="leave out harder puzzles (default: %(default)s)")

    analyze = commands.add_parser("analyze", help="find the mistakes in a player's games")
    analyze.set_defaults(run=analyze_command)
    analyze.add_argument("--username", required=True, help="your name on the site")
    analyze.add_argument("--site", choices=("chesscom", "lichess"), help="where you play (default: chesscom)")
    analyze.add_argument("--pgn", type=Path, help="use the games in this PGN file, nothing is downloaded")
    analyze.add_argument("--months", type=_positive, help="only the latest N months")
    analyze.add_argument("--since", metavar="YYYY-MM", help="first month")
    analyze.add_argument("--until", metavar="YYYY-MM", help="last month")
    analyze.add_argument("--max-games", type=_positive, default=pipeline.DEFAULT_GAMES, help="newest N games (default: %(default)s)")
    analyze.add_argument("--time-class", choices=sources.TIME_CLASSES, help="only this time control")
    analyze.add_argument("--all", action="store_true", help="also analyse games again that are already stored")
    analyze.add_argument("--engine", type=Path, help="path to a UCI engine (default: Stockfish)")
    analyze.add_argument("--depth", type=_positive, default=10, help="search depth for every move (default: %(default)s)")
    analyze.add_argument("--verify-depth", type=_positive, default=16, help="search depth for suspected mistakes (default: %(default)s)")
    analyze.add_argument("--movetime-ms", type=_positive, help="time per move instead of depth")
    analyze.add_argument("--threads", type=_positive, help="engine threads")
    analyze.add_argument("--hash-mb", type=_positive, help="engine memory in MB")
    points = "winning chances lost, in points out of 100 (default: %(default)g)"
    analyze.add_argument("--inaccuracy", type=float, default=5.0, help=f"smallest slip to report: {points}")
    analyze.add_argument("--mistake", type=float, default=10.0, help=f"from here it is a mistake: {points}")
    analyze.add_argument("--blunder", type=float, default=15.0, help=f"from here it is a blunder: {points}")
    analyze.add_argument("--output-dir", type=Path, help="folder for the report (default: a new one in the Blunder Lab folder)")

    solve = commands.add_parser("solve", help="practise in the terminal")
    solve.set_defaults(run=solve_command)
    solve.add_argument("--player", help="whose practice (default: the player analysed last)")
    solve.add_argument("--puzzles", type=Path, help="practise a puzzles.csv file instead of today's list")
    solve.add_argument("--size", type=_positive, help="number of positions (default: 10, or the whole file)")
    solve.add_argument("--more", action="store_true", help="go on after today's list is finished")
    solve.add_argument("--engine", type=Path, help="path to a UCI engine (default: Stockfish)")
    solve.add_argument("--no-engine", action="store_true", help="only accept the saved best move")
    return parser


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _port(text: str) -> int:
    value = int(text)
    if not 0 <= value <= 65535:
        raise argparse.ArgumentTypeError("must be between 0 and 65535")
    return value


# ---------- setup ----------


def install_engine_command(args: argparse.Namespace) -> None:
    path = engine_install.install(args.dest, force=args.force, progress_cb=_download_progress())
    print(f"Stockfish is ready: {path}")


def install_puzzles_command(args: argparse.Namespace) -> None:
    print("Getting puzzles from Lichess. This takes a few minutes.")
    count = puzzledb.download_and_build(
        max_rating=args.max_rating, progress_cb=_download_progress()
    )
    print(f"{count:,} puzzles are ready.")


def _download_progress() -> Callable[[int, int], None]:
    shown = -10

    def show(done: int, total: int) -> None:
        nonlocal shown
        percent = 100 * done // total if total else 0
        if percent >= shown + 10:
            shown = percent
            print(f"  {percent}%", flush=True)

    return show


# ---------- analyze ----------


def analyze_command(args: argparse.Namespace) -> None:
    if not args.inaccuracy <= args.mistake <= args.blunder:
        raise UserFacingError("--inaccuracy, --mistake and --blunder must go from small to large.")
    settings = AnalysisSettings(
        username=args.username,
        engine_path=engine_install.resolve_engine(args.engine),
        depth=args.depth,
        verify_depth=args.verify_depth,
        movetime_ms=args.movetime_ms,
        threads=args.threads,
        hash_mb=args.hash_mb,
        inaccuracy=args.inaccuracy,
        mistake=args.mistake,
        blunder=args.blunder,
    )
    site, games = args.site or "chesscom", None
    if args.pgn:
        if args.months or args.since or args.until:
            raise UserFacingError("--months, --since and --until do not work together with --pgn.")
        games = sources.load_pgn(args.pgn, args.username)
        site = args.site or _site_of(games.sources)

    finished: List[analysis.GameAnalysis] = []
    player: Dict[str, str] = {}

    def show(phase: str, done: int, total: int, label: str) -> None:
        if phase == "analyzing" and done:
            print(f"[{done}/{total}] {label}{_found(finished[-1])}", flush=True)
        elif label:
            print(f"{label}...", flush=True)

    try:
        update = pipeline.update_player(
            Library(),
            site,
            args.username,
            settings,
            games=games,
            max_games=args.max_games,
            time_class=args.time_class,
            months=args.months,
            since=args.since,
            until=args.until,
            everything=args.all,
            progress=show,
            on_player=player.update,
            on_game=finished.append,
        )
    finally:
        # Also after Ctrl-C: the games that were finished are worth a report.
        if finished:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            folder = args.output_dir or paths.analysis_dir() / f"{_file_name(player['username'])}_{stamp}"
            folder = folder.expanduser().resolve()
            try:
                analysis.write_outputs(settings, finished, folder)
            except OSError as exc:
                raise UserFacingError(f"Could not write the report to {folder}: {exc}") from exc
            print(f"Report: {folder / 'report.md'}")

    print(f"{_count(update.new_games, 'new game')} analysed.", end="")
    if update.already_known:
        print(f" {_count(update.already_known, 'game')} known already.", end="")
    if update.failed:
        print(f" {_count(update.failed, 'game')} could not be analysed (see the report).", end="")
    if update.skipped_variants:
        print(f" {_count(update.skipped_variants, 'variant game')} left out.", end="")
    print("\nPractise with: blunder-lab solve, or open the app with: blunder-lab")


def _site_of(games: Sequence[sources.GameSource]) -> str:
    keys = [sources.game_key(game) for game in games]
    for site, address in (("chesscom", "https://www.chess.com/"), ("lichess", "https://lichess.org/")):
        if any(key.startswith(address) for key in keys):
            return site
    return "pgn"


def _file_name(username: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in username)


def _found(result: analysis.GameAnalysis) -> str:
    if result.error:
        return ": could not be analysed"
    big = sum(1 for finding in result.findings if finding.study_worthy)
    return f": {_count(big, 'big moment')}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


# ---------- solve ----------


class Quit(Exception):
    """The player typed quit, or there is nothing left to read."""


def solve_command(args: argparse.Namespace) -> None:
    engine = _open_grader(args)
    try:
        if args.puzzles:
            solved, tried = _solve_file(_read_puzzles(args.puzzles)[: args.size], engine)
        else:
            solved, tried = _solve_today(args, engine)
    finally:
        if engine:
            engine.close()
    if tried:
        print(f"{solved} of {tried} right on the first try.")


def _open_grader(args: argparse.Namespace) -> Optional[SharedEngine]:
    if args.no_engine:
        return None
    try:
        path = engine_install.resolve_engine(args.engine)
    except UserFacingError:
        if args.engine:
            raise
        print("No chess engine found, so only the saved best move counts as right.\n", file=sys.stderr)
        return None
    engine = SharedEngine(path=path)
    if not engine.run(lambda started: started):
        raise UserFacingError(f"The engine could not be started: {path}")
    return engine


def _with_engine(engine: Optional[SharedEngine], judge: Callable):
    """``judge(engine)``; without an engine, or when it crashes, only the saved move is right."""
    return engine.run(judge) if engine else judge(None)


def _find_player(lib: Library, name: Optional[str]) -> dict:
    players = lib.players()
    if not players:
        raise UserFacingError(
            "There are no games yet. Run: blunder-lab analyze --username YOUR_NAME"
        )
    if not name:
        return players[0]
    wanted = name.strip().casefold()
    for player in players:
        if player["username"].casefold() == wanted:
            return player
    names = ", ".join(player["display"] for player in players)
    raise UserFacingError(f"There is no player called {name!r} here. There is: {names}.")


def _solve_today(args: argparse.Namespace, engine) -> tuple:
    lib = Library()
    player = _find_player(lib, args.player)
    size = args.size or 10
    cards = training.today(lib, player["id"], size, extra=args.more)
    if not cards:
        print(f"{player['display']} is done for today. For more positions: blunder-lab solve --more")
        return 0, 0
    print(f"Practice for {player['display']}.")
    print(_COMMANDS)
    first_tries: Dict[int, bool] = {}
    skipped: set = set()
    try:
        while cards:
            card_id = cards[0]["id"]
            outcome = _solve_card(lib, cards[0], len(cards), engine)
            if outcome is None:
                skipped.add(card_id)
            else:
                first_tries.setdefault(card_id, outcome)
            queue = training.today(lib, player["id"], size)
            cards = [card for card in queue if card["id"] not in skipped]
    except Quit:
        pass
    summary = training.today_summary(lib, player["id"])
    print(f"Today: {summary['done']} of {summary['total']} done.")
    return sum(first_tries.values()), len(first_tries)


_COMMANDS = "Type a move (Nf3 or g1f3), or: hint, show, skip, quit.\n"


def _solve_card(lib: Library, card: dict, left: int, engine) -> Optional[bool]:
    """True for a clean solve, False after a miss, None when skipped untouched."""
    position = training.position(lib, card["id"], again=card["state"] == "again")
    context = position["context"]
    if context["source"] == "lichess":
        origin = "A Lichess puzzle"
    elif context.get("opponent"):
        origin = f"From your game against {context['opponent']}, {context['date']}, move {context['move_number']}"
    else:
        origin = "From your openings"
    print(f"{_count(left, 'position')} to go. {origin}.")
    touched = False
    side = "White" if position["side"] == "white" else "Black"
    fen, step = position["fen"], 0
    print(render_board(chess.Board(fen)))
    print(f"You are {side}. Find a good move.")
    while True:
        text = _ask()
        if text == "skip":
            print("  Left for later.\n")
            return False if touched else None
        try:
            if text == "hint":
                print(f"  {training.hint(lib, card['id'], step)['text']}")
                touched = True
                continue
            if text == "show":
                _print_answer(training.reveal(lib, card["id"]))
                return False
            result = _with_engine(engine, lambda started: training.answer(
                lib, card["id"], text, step, engine=started, limit=GRADE_LIMIT
            ))
        except UserFacingError as exc:
            print(f"  {exc}")
            continue
        print(f"  {result['your_san']}: {result['verdict']}")
        if not result["correct"]:
            touched = True
            if result["refutation"]:
                print(f"  The answer would be {result['refutation']['san']}.")
            print("  Try again, or type show.")
        elif result["done"]:
            _print_answer(result)
            return result["clean"]
        else:
            step = result["next_step"]
            print(f"  They play {result['reply']['san']}. And now?")
            print(render_board(chess.Board(result["fen"]), chess.WHITE if side == "White" else chess.BLACK))


def _print_answer(sheet: dict) -> None:
    line = " ".join(move["san"] for move in sheet["line"])
    print(f"  Best was {sheet['best_san']}" + (f" ({line})." if line != sheet["best_san"] else "."))
    if sheet["note"]:
        print(f"  {sheet['note']}")
    print()


def _ask() -> str:
    """The next command or move. Commands also work by their first letter."""
    while True:
        try:
            text = input("Your move: ").strip()
        except EOFError:
            print()
            raise Quit from None
        command = {"q": "quit", "s": "skip", "h": "hint"}.get(text, text.lower())
        if command == "quit":
            raise Quit
        if command in ("skip", "hint", "show"):
            return command
        if text:
            return text


def _read_puzzles(path: Path) -> List[Dict[str, str]]:
    path = path.expanduser()
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            rows = [row for row in csv.DictReader(handle) if _is_puzzle(row)]
    except FileNotFoundError:
        raise UserFacingError(f"Puzzle file does not exist: {path}") from None
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise UserFacingError(f"Could not read {path}: {exc}") from exc
    if not rows:
        raise UserFacingError(f"There are no puzzles in {path}.")
    return rows


def _is_puzzle(row: Dict[str, str]) -> bool:
    try:
        board = chess.Board(row.get("fen") or "")
        return chess.Move.from_uci(row.get("best_move_uci") or "") in board.legal_moves
    except ValueError:
        return False


def _solve_file(rows: List[Dict[str, str]], engine) -> tuple:
    """Practice from a file is not part of the library, so nothing is recorded."""
    print(_COMMANDS)
    solved = tried = 0
    try:
        for number, row in enumerate(rows, start=1):
            board = chess.Board(row["fen"])
            best = chess.Move.from_uci(row["best_move_uci"])
            print(f"Position {number} of {len(rows)}")
            print(render_board(board))
            print(f"You are {'White' if board.turn else 'Black'}. Find a good move.")
            outcome = _solve_row(board, best, engine)
            if outcome is None:
                continue
            tried += 1
            solved += outcome
            print(f"  Best was {board.san(best)} ({row.get('pv_san') or board.san(best)}).\n")
    except Quit:
        pass
    return solved, tried


def _solve_row(board: chess.Board, best: chess.Move, engine) -> Optional[bool]:
    clean = True
    while True:
        text = _ask()
        if text == "skip":
            print("  Skipped.\n")
            return None
        if text == "show":
            return False
        if text == "hint":
            piece = chess.piece_name(board.piece_type_at(best.from_square) or chess.PAWN)
            print(f"  Look at your {piece} on {chess.square_name(best.from_square)}.")
            clean = False
            continue
        try:
            move = training.parse_move(board, text)
        except UserFacingError as exc:
            print(f"  {exc}")
            continue
        grade = _with_engine(
            engine, lambda started: scoring.grade_move(board, move, best.uci(), started, GRADE_LIMIT)
        )
        print(f"  {board.san(move)}: {grade.verdict}")
        if grade.correct:
            return clean
        clean = False
        print("  Try again, or type show.")


def render_board(board: chess.Board, side: Optional[chess.Color] = None) -> str:
    """The board as text, seen from ``side`` (default: whoever is to move)."""
    white = board.turn if side is None else side
    ranks = range(7, -1, -1) if white else range(8)
    files = range(8) if white else range(7, -1, -1)
    lines = []
    for rank in ranks:
        pieces = (board.piece_at(chess.square(file, rank)) for file in files)
        lines.append(" ".join([str(rank + 1), *(p.symbol() if p else "." for p in pieces)]))
    lines.append("  " + " ".join(chess.FILE_NAMES[file] for file in files))
    return "\n".join(lines)


# ---------- gui ----------


def gui_command(args: argparse.Namespace) -> None:
    try:
        from web import server
    except ModuleNotFoundError as exc:
        if exc.name not in ("flask", "werkzeug"):
            raise
        raise UserFacingError(
            "The app needs one more free package: run "
            '"python3 -m pip install -r requirements-web.txt", then try again.'
        ) from exc
    clean = server.run(args.host, args.port, PORTS_TO_TRY, open_browser=not args.no_open)
    if not clean:
        # An analysis is in the middle of a game. Finished games are saved, and the engine
        # stops by itself when we are gone, so there is no reason to keep anyone waiting.
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
