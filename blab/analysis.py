"""Engine analysis of a player's games: a quick look at every move, then a careful one
at the few that matter.

The quick pass only decides what deserves a second look; every number that is kept for
a flagged move comes from the deeper pass. Shallow evaluations jump around enough that
one flag in five used to disappear on a second look.
"""

from __future__ import annotations

import asyncio
import csv
import re
from collections import Counter
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

import chess
import chess.engine
import chess.pgn

from blab import classify
from blab.errors import UserFacingError
from blab.models import (
    AnalysisSettings,
    GameAnalysis,
    GameSource,
    MATE_THRESHOLD,
    MoveFinding,
)
from blab.scoring import (
    has_short_mate,
    mate_look,
    pv_moves,
    score_for_color,
    severity,
    terminal_score,
    win_loss,
    win_percent,
)

APP_NAME = "Blunder Lab"
CLEARLY_WINNING_CP = 300
CLEAR_GAP = 10.0  # win-chance points by which a puzzle's answer must beat everything else
MAX_USER_MOVES = 3

ProgressCallback = Callable[[str, int, int, str], None]


# ---------- running ----------

def configure_engine(engine: chess.engine.SimpleEngine, settings: AnalysisSettings) -> None:
    wanted = {"Threads": settings.threads, "Hash": settings.hash_mb}
    options = {k: v for k, v in wanted.items() if v is not None and k in engine.options}
    if options:
        engine.configure(options)


# Far more than a search to these depths needs. Without a time limit python-chess waits for
# ever for an engine that hangs; with one it gives up ten seconds after that.
MAX_SECONDS = 30.0


def engine_limits(settings: AnalysisSettings) -> Tuple[chess.engine.Limit, chess.engine.Limit]:
    """(quick look, careful look)."""
    if settings.movetime_ms:
        seconds = settings.movetime_ms / 1000
        return chess.engine.Limit(time=seconds), chess.engine.Limit(time=seconds * 4)
    quick = settings.depth or 10
    return tuple(
        chess.engine.Limit(depth=depth, time=MAX_SECONDS)
        for depth in (quick, max(quick, settings.verify_depth))
    )


def open_engine(settings: AnalysisSettings) -> chess.engine.SimpleEngine:
    try:
        engine = chess.engine.SimpleEngine.popen_uci(str(settings.engine_path))
    except FileNotFoundError as exc:
        raise UserFacingError(f"Engine not found: {settings.engine_path}") from exc
    except (OSError, chess.engine.EngineError) as exc:
        raise UserFacingError(f"The engine could not be started: {exc}") from exc
    try:
        configure_engine(engine, settings)
    except chess.engine.EngineError as exc:
        engine.close()
        raise UserFacingError(f"The engine rejected its settings: {exc}") from exc
    return engine


def run_analysis(
    settings: AnalysisSettings,
    sources: Sequence[GameSource],
    progress_cb: Optional[ProgressCallback] = None,
    on_game: Optional[Callable[[GameAnalysis], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> List[GameAnalysis]:
    """Analyse games one by one.

    ``progress_cb(phase, done, total, label)`` gets phase "analyzing", then "done".
    ``on_game`` is called after each game so nothing is lost if a later one fails or the
    run is stopped. A game that fails is returned with ``error`` set. Opens its own
    engine process.
    """
    report = progress_cb or (lambda phase, done, total, label: None)
    results: List[GameAnalysis] = []
    total = len(sources)
    engine = open_engine(settings)
    try:
        report("analyzing", 0, total, "")
        for index, source in enumerate(sources, start=1):
            if should_stop is not None and should_stop():
                break
            try:
                result = analyze_game(source, index, settings, engine)
            except Exception as exc:  # one odd game must not cost the player the others
                result = _describe_game(source, settings)
                result.error = f"{type(exc).__name__}: {exc}"
                hung = isinstance(exc, asyncio.TimeoutError)
                if hung:
                    result.error = "EngineTimeout: the engine did not answer"
                    engine.close()
                elif isinstance(exc, chess.engine.EngineTerminatedError):
                    quit_engine(engine)
                if hung or isinstance(exc, chess.engine.EngineTerminatedError):
                    engine = open_engine(settings)
            results.append(result)
            if on_game is not None:
                on_game(result)
            report("analyzing", index, total, _progress_label(result))
    finally:
        quit_engine(engine)
    report("done", len(results), total, "done")
    return results


def quit_engine(engine: chess.engine.SimpleEngine) -> None:
    try:
        engine.quit()
    except (chess.engine.EngineError, asyncio.TimeoutError):
        engine.close()


def _progress_label(result: GameAnalysis) -> str:
    label = f"{result.game_date} vs {result.opponent or '?'}"
    if result.error:
        return f"{label}: skipped ({result.error})"
    puzzles = sum(1 for f in result.findings if f.puzzle_type)
    return f"{label}: {_plural(len(result.findings), 'finding')}, {_plural(puzzles, 'puzzle')}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# ---------- one game ----------

def analyze_game(
    source: GameSource,
    index: int,
    settings: AnalysisSettings,
    engine: chess.engine.SimpleEngine,
) -> GameAnalysis:
    result = _describe_game(source, settings)
    if not result.user_color:
        result.error = f"{settings.username} did not play in this game."
        return result
    user = chess.WHITE if result.user_color == "White" else chess.BLACK
    quick, _ = engine_limits(settings)
    # A fresh token makes the engine forget earlier games, so a game analysed twice
    # gives the same answers whatever was analysed before it.
    token = object()

    winning_streak: Optional[Tuple[str, int, int]] = None
    base, increment = parse_time_control(source.game.headers.get("TimeControl", ""))
    previous_clock = base
    for node in source.game.mainline():
        board = node.parent.board()
        if board.turn != user:
            continue
        clock = node.clock()
        spent = None
        if clock is not None and previous_clock is not None and base:
            spent = round(max(0.0, previous_clock + increment - clock), 1)
        previous_clock = clock
        ply = node.ply()
        if ply <= settings.skip_opening_plies:
            continue

        board = board.copy(stack=False)
        move = node.move
        info = engine.analyse(board, quick, game=token)
        line = pv_moves(info)
        if not line:
            continue
        before_cp, _ = score_for_color(info, user)
        result.moves_analyzed += 1

        if result.let_slip_fen is None and result.result in ("loss", "draw"):
            if before_cp < CLEARLY_WINNING_CP:
                winning_streak = None
            elif winning_streak is None:
                winning_streak = (board.fen(), before_cp, ply)
            else:
                result.let_slip_fen, result.let_slip_eval_cp, result.let_slip_ply = winning_streak

        if line[0] == move:
            continue
        after_cp, _, _ = _look_after(board, move, engine, quick, token)
        loss = win_loss(before_cp, after_cp)
        if severity(before_cp, after_cp, settings):
            finding = _verify(board, move, engine, settings, token)
            loss = finding.win_loss if finding else 0.0
            if finding and finding.kind:
                finding.game_index = index
                finding.game_date = result.game_date
                finding.time_class = result.time_class
                finding.url = result.url
                finding.white = source.game.headers.get("White", "")
                finding.black = source.game.headers.get("Black", "")
                finding.ply = ply
                finding.seconds_spent = spent
                finding.clock_left = clock
                result.findings.append(finding)
        result.total_win_loss += loss
    result.total_win_loss = round(result.total_win_loss, 2)
    return result


def _look_after(
    board: chess.Board,
    move: chess.Move,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
    token: object,
) -> Tuple[int, str, List[chess.Move]]:
    """Evaluation for the mover once ``move`` is played, and the opponent's best line."""
    after = board.copy(stack=False)
    after.push(move)
    finished = terminal_score(after, board.turn)
    if finished:
        return finished[0], finished[1], []
    info = engine.analyse(after, limit, game=token)
    cp, text = score_for_color(info, board.turn)
    return cp, text, pv_moves(info)


def _verify(
    board: chess.Board,
    move: chess.Move,
    engine: chess.engine.SimpleEngine,
    settings: AnalysisSettings,
    token: object,
) -> Optional[MoveFinding]:
    """Look again, deeper. None when the move turns out to be the best one.

    The finding has an empty ``kind`` when the loss turned out too small to report;
    its ``win_loss`` still counts towards the game's total.
    """
    user = board.turn
    _, careful = engine_limits(settings)
    info = engine.analyse(board, careful, game=token)
    best_line = pv_moves(info)
    if not best_line or best_line[0] == move:
        return None
    before_cp, before_text = score_for_color(info, user)
    after_cp, after_text, reply_line = _look_after(board, move, engine, careful, token)
    deeper = mate_look(before_cp, after_cp, careful)
    if deeper:
        found = _look_after(board, move, engine, deeper, token)
        if found[0] >= MATE_THRESHOLD:
            after_cp, after_text, reply_line = found
    loss = win_loss(before_cp, after_cp)
    kind = severity(before_cp, after_cp, settings) or ""

    best_line = best_line[: settings.max_pv_moves]
    reply_line = reply_line[: settings.max_pv_moves]
    after = board.copy(stack=False)
    after.push(move)
    cause = classify.classify(board, move, best_line, reply_line, before_cp, after_cp)
    finding = MoveFinding(
        kind=kind,
        game_index=0,
        game_date="",
        time_class="",
        url="",
        white="",
        black="",
        user_color="White" if user == chess.WHITE else "Black",
        ply=0,
        move_number=board.fullmove_number,
        fen=board.fen(),
        your_move_san=board.san(move),
        your_move_uci=move.uci(),
        best_move_san=board.san(best_line[0]),
        best_move_uci=best_line[0].uci(),
        eval_before_cp=before_cp,
        eval_after_cp=after_cp,
        eval_before=before_text,
        eval_after=after_text,
        win_before=round(win_percent(before_cp), 2),
        win_after=round(win_percent(after_cp), 2),
        win_loss=round(loss, 2),
        pv_san=line_san(board, best_line),
        pv_uci=" ".join(m.uci() for m in best_line),
        reply_san=line_san(after, reply_line),
        reply_uci=" ".join(m.uci() for m in reply_line),
        category=cause.category,
        motifs=", ".join(cause.motifs),
        phase=cause.phase,
        lost_piece=cause.lost_piece,
        lost_square=cause.lost_square,
        material_lost=cause.material_lost,
        material_missed=cause.material_missed,
    )
    if kind:
        _make_puzzle(finding, board, best_line, settings, engine, careful, token)
    return finding


def line_san(board: chess.Board, moves: Iterable[chess.Move]) -> str:
    return " ".join(step.san for step in classify.walk(board, list(moves)))


# ---------- puzzles ----------

def _is_clear(
    board: chess.Board,
    best: chess.Move,
    best_cp: int,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
    token: object,
) -> bool:
    """Is ``best`` clearly the answer? Asks the engine for the best of the other moves.

    A short mate always is: the grader accepts every move that forces mate.
    """
    others = [move for move in board.legal_moves if move != best]
    if has_short_mate(best_cp) or not others:
        return True
    info = engine.analyse(board, limit, root_moves=others, game=token)
    return win_loss(best_cp, score_for_color(info, board.turn)[0]) >= CLEAR_GAP


LOSS_CATEGORIES = (
    "walked_into_mate",
    "hung_piece",
    "allowed_fork",
    "allowed_pin_skewer",
    "allowed_discovered",
    "trade_counting_error",
)
WIN_CATEGORIES = ("missed_mate", "missed_free_capture", "missed_tactic")


def _make_puzzle(
    finding: MoveFinding,
    board: chess.Board,
    best_line: List[chess.Move],
    settings: AnalysisSettings,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
    token: object,
) -> None:
    """Decide whether the position is worth practising, and what counts as solving it."""
    if finding.win_loss < settings.puzzle_min_loss and finding.category != "missed_mate":
        return
    if finding.eval_before_cp < settings.puzzle_min_eval_cp:
        return
    loses = finding.category in LOSS_CATEGORIES
    prize = classify.read_line(board, best_line, board.turn)
    if finding.category in WIN_CATEGORIES or (loses and prize.serious and not prize.only_pawns):
        if _is_clear(board, best_line[0], finding.eval_before_cp, engine, limit, token):
            finding.puzzle_type = "win"
            solution = _solution(board, best_line, prize, engine, limit, token)
            finding.solution_uci = " ".join(m.uci() for m in solution)
            return
    if loses or (finding.category == "dropped_pawn" and finding.lost_piece == "pawn"):
        finding.puzzle_type = "safe"
        finding.solution_uci = finding.best_move_uci


def _solution(
    board: chess.Board,
    best_line: List[chess.Move],
    prize: classify.Swing,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
    token: object,
) -> List[chess.Move]:
    """The moves to find: on past the first while there is still something to win and
    each next move is clearly the only good one."""
    solution = [best_line[0]]
    line = list(best_line)
    # With no mate in sight the puzzle is over once the winning capture is made.
    last_ply = prize.event or 0
    current = board.copy(stack=False)
    current.push(best_line[0])
    while len(solution) < 2 * MAX_USER_MOVES - 1 and len(line) > len(solution):
        reply = line[len(solution)]
        if reply not in current.legal_moves:
            break
        current.push(reply)
        if current.is_game_over():
            break
        info = engine.analyse(current, limit, game=token)
        continuation = pv_moves(info)
        cp, _ = score_for_color(info, board.turn)
        if not continuation or not (has_short_mate(cp) or len(solution) < last_ply):
            break
        if not _is_clear(current, continuation[0], cp, engine, limit, token):
            break
        solution += [reply, continuation[0]]
        line = solution + continuation[1:]
        current.push(continuation[0])
        if current.is_game_over():
            break
    return solution


# ---------- describing a game ----------

def _describe_game(source: GameSource, settings: AnalysisSettings) -> GameAnalysis:
    """Everything known about a game before the engine looks at it."""
    from blab.sources import game_key

    headers = source.game.headers
    white, black = headers.get("White", ""), headers.get("Black", "")
    name = settings.username.strip().lower()
    color = "White" if white.strip().lower() == name else "Black" if black.strip().lower() == name else ""
    ours, theirs = ("BlackElo", "WhiteElo") if color == "Black" else ("WhiteElo", "BlackElo")
    return GameAnalysis(
        source=source,
        game_key=game_key(source),
        url=game_url(source),
        played_at=played_at(source),
        game_date=game_date(source),
        time_class=time_class(source),
        user_color=color,
        opponent=white if color == "Black" else black,
        result=_result(headers.get("Result", "*"), color),
        termination=headers.get("Termination", ""),
        user_rating=_rating(headers.get(ours, "")),
        opponent_rating=_rating(headers.get(theirs, "")),
        eco=_known(headers.get("ECO", "")),
        opening=opening_name(headers),
        moves_analyzed=0,
        total_win_loss=0.0,
    )


def _known(value: str) -> str:
    return "" if value.strip() in ("?", "-") else value.strip()


def _rating(value: str) -> Optional[int]:
    return int(value) if value.strip().isdigit() and int(value) > 0 else None


def _result(result: str, color: str) -> str:
    if result == "1/2-1/2":
        return "draw"
    if not color or result not in ("1-0", "0-1"):
        return "unknown"
    return "win" if (result == "1-0") == (color == "White") else "loss"


def game_url(source: GameSource) -> str:
    """The game's web address. Only http(s): a PGN can carry anything in these tags."""
    headers = source.game.headers
    for value in (source.raw_game.get("url"), headers.get("Link"), headers.get("Site")):
        if str(value or "").startswith(("https://", "http://")):
            return str(value)
    return ""


def played_at(source: GameSource) -> int:
    end = source.raw_game.get("end_time")
    if isinstance(end, (int, float)) and end > 0:
        return int(end)
    headers = source.game.headers
    for day, clock in (("EndDate", "EndTime"), ("UTCDate", "UTCTime"), ("Date", "")):
        text = f"{headers.get(day, '')} {headers.get(clock, '') if clock else ''}".strip()
        for pattern in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d"):
            try:
                return int(datetime.strptime(text, pattern).replace(tzinfo=timezone.utc).timestamp())
            except (ValueError, OverflowError):
                continue
    return 0


def game_date(source: GameSource) -> str:
    end = source.raw_game.get("end_time")
    if isinstance(end, int) and end > 0:
        return datetime.fromtimestamp(end, timezone.utc).strftime("%Y-%m-%d")
    headers = source.game.headers
    return (headers.get("UTCDate") or headers.get("Date") or "????.??.??").replace(".", "-")


def parse_time_control(value: str) -> Tuple[Optional[float], float]:
    """(starting seconds, increment). (None, 0) for daily games and anything unusual."""
    match = re.fullmatch(r"(\d+)(?:\+(\d+(?:\.\d+)?))?", value.strip())
    if not match:
        return None, 0.0
    return float(match.group(1)), float(match.group(2) or 0)


def time_class(source: GameSource) -> str:
    known = source.raw_game.get("time_class")
    if known:
        return str(known)
    control = source.game.headers.get("TimeControl", "")
    if "/" in control:
        return "daily"
    base, increment = parse_time_control(control)
    if base is None:
        return ""
    length = base + 40 * increment
    return "bullet" if length < 180 else "blitz" if length < 600 else "rapid"


def opening_name(headers: chess.pgn.Headers) -> str:
    """Opening name from the tag, or from the last part of Chess.com's ECOUrl."""
    name = _known(headers.get("Opening", ""))
    if name:
        return name
    slug = headers.get("ECOUrl", "").rstrip("/").rpartition("/")[2]
    words = re.split(r"-(?=\d+\.)|\.\.\.", slug)[0]  # drop the move list at the end
    return words.replace("-", " ").strip()


# ---------- files ----------

CSV_FIELDS = [f.name for f in fields(MoveFinding)]


def write_outputs(
    settings: AnalysisSettings, analyses: Sequence[GameAnalysis], output_dir: Path
) -> None:
    """report.md, blunders.csv, puzzles.csv, puzzles.pgn and raw_games.pgn."""
    output_dir.mkdir(parents=True, exist_ok=True)
    findings = [finding for analysis in analyses for finding in analysis.findings]
    puzzles = [finding for finding in findings if finding.puzzle_type]
    write_findings_csv(findings, output_dir / "blunders.csv")
    write_findings_csv(puzzles, output_dir / "puzzles.csv")
    write_puzzles_pgn(puzzles, output_dir / "puzzles.pgn")
    write_raw_games_pgn([analysis.source for analysis in analyses], output_dir / "raw_games.pgn")
    report = "\n".join(report_lines(settings, analyses, output_dir)) + "\n"
    (output_dir / "report.md").write_text(report, encoding="utf-8")


def write_findings_csv(findings: Sequence[MoveFinding], output_path: Path) -> None:
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(asdict(finding) for finding in findings)


def write_raw_games_pgn(sources: Sequence[GameSource], output_path: Path) -> None:
    chunks = []
    for source in sources:
        pgn = source.raw_game.get("pgn")
        chunks.append(pgn.strip() if isinstance(pgn, str) else _export(source.game))
    output_path.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")


def _export(game: chess.pgn.Game) -> str:
    return game.accept(chess.pgn.StringExporter(headers=True, variations=True, comments=True)).strip()


def write_puzzles_pgn(puzzles: Sequence[MoveFinding], output_path: Path) -> None:
    chunks = []
    for index, puzzle in enumerate(puzzles, start=1):
        board = chess.Board(puzzle.fen)
        game = chess.pgn.Game()
        game.setup(board)
        game.headers["Event"] = f"{APP_NAME} Puzzle {index}"
        game.headers["Site"] = puzzle.url or "?"
        game.headers["Date"] = puzzle.game_date.replace("-", ".")
        game.headers["White"] = puzzle.white
        game.headers["Black"] = puzzle.black
        game.headers["Annotator"] = APP_NAME
        node: chess.pgn.GameNode = game
        for uci in (puzzle.pv_uci or puzzle.best_move_uci).split():
            node = node.add_variation(chess.Move.from_uci(uci))
        chunks.append(_export(game))
    output_path.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")


def report_lines(
    settings: AnalysisSettings, analyses: Sequence[GameAnalysis], output_dir: Path
) -> List[str]:
    from blab import notes, profile

    analyzed = [a for a in analyses if not a.error]
    findings = [finding for a in analyzed for finding in a.findings]
    study = [f for f in findings if f.study_worthy]
    kinds = Counter(f.kind for f in findings)
    puzzles = sum(1 for f in findings if f.puzzle_type)
    results = Counter(a.result for a in analyzed)
    lines = [
        f"# {settings.username}: {APP_NAME} report",
        "",
        f"Made on {datetime.now().strftime('%Y-%m-%d %H:%M')} from "
        f"{_plural(len(analyzed), 'game')} "
        f"({results['win']} won, {results['loss']} lost, {results['draw']} drawn). "
        f"{limit_description(settings)}.",
        "",
        "## Summary",
        "",
        f"- Moves worth studying: {len(study)}",
        f"- Blunders: {kinds['blunder']}, mistakes: {kinds['mistake']}, "
        f"smaller slips: {kinds['inaccuracy']}",
        f"- Training puzzles: {puzzles}",
        "",
    ]
    lines += profile.format_profile_lines(
        profile.build_error_profile([asdict(f) for f in findings], games=len(analyzed))
    )
    lines += _games_to_review(analyzed)

    lines += ["## Biggest moments", ""]
    if not study:
        lines += ["No big mistakes in these games.", ""]
    for index, finding in enumerate(sorted(study, key=lambda f: -f.win_loss)[:25], start=1):
        number = f"{finding.move_number}{'.' if finding.user_color == 'White' else '...'}"
        row = asdict(finding)
        lines += [
            f"### {index}. {number} {finding.your_move_san}",
            "",
            f"{notes.verdict(row)} {notes.note(row)}",
            "",
            f"- Game: {finding.game_date}, {finding.white} vs {finding.black}",
            f"- Better: {finding.pv_san or finding.best_move_san}",
            f"- Position (FEN): `{finding.fen}`",
        ]
        if finding.url:
            lines.append(f"- Link: {finding.url}")
        lines.append("")

    failed = [a for a in analyses if a.error]
    if failed:
        lines += ["## Games that could not be analysed", ""]
        lines += [f"- {a.game_date} vs {a.opponent or '?'}: {a.error}" for a in failed]
        lines.append("")
    if puzzles:
        lines += [
            "## Practise these",
            "",
            "```bash",
            f'python3 blunder_lab.py solve --puzzles "{output_dir / "puzzles.csv"}"',
            "```",
            "",
        ]
    return lines


def _games_to_review(analyses: Sequence[GameAnalysis]) -> List[str]:
    """Games with the most to learn from, by winning chances lost in study-worthy moves."""
    def cost(analysis: GameAnalysis) -> float:
        return sum(f.win_loss for f in analysis.findings if f.study_worthy)

    ranked = [a for a in sorted(analyses, key=cost, reverse=True) if cost(a) > 0][:5]
    if not ranked:
        return []
    lines = ["## Games to look at first", ""]
    for analysis in ranked:
        count = sum(1 for f in analysis.findings if f.study_worthy)
        text = f"- {analysis.game_date} vs {analysis.opponent}: {_plural(count, 'big moment')}"
        if analysis.let_slip_fen:
            text += ", and you had a clearly winning position"
        lines.append(text + (f" ({analysis.url})" if analysis.url else ""))
    lines.append("")
    return lines


def limit_description(settings: AnalysisSettings) -> str:
    if settings.movetime_ms:
        return f"Engine time: {settings.movetime_ms} ms per position, four times that for flagged moves"
    return f"Engine depth: {settings.depth or 10}, then {settings.verify_depth} for flagged moves"
