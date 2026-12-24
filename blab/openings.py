"""Opening mistakes the player makes again and again.

One bad opening move proves little; the same bad move from the same position in several
games is a habit worth an evening. Positions are compared without move counters, so
different move orders that reach the same position count together.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence, Tuple

import chess
import chess.engine
import chess.pgn

from . import notes, scoring
from .models import GameSource

# Below this the game was already going badly and another weak move is not an opening habit.
BADLY_LOST_CP = -300
CONFIRM_EXTRA_DEPTH = 4  # a borderline loss is checked once more, a little deeper
MIN_LOSS = 10.0  # win-chance points: the same cut-off as any other mistake worth studying
MAX_EXAMPLES = 3
LINE_MOVES = 8


def find_repeats(
    sources: Sequence[GameSource],
    username: str,
    engine: chess.engine.SimpleEngine,
    depth: int = 12,
    min_count: int = 2,
    min_loss: float = MIN_LOSS,
    max_ply: int = 20,
    should_stop: Optional[Callable[[], bool]] = None,
) -> List[dict]:
    """Repeated costly moves in the first ``max_ply`` half-moves, worst habit first.

    A move only counts if it changes how the game stands, for example from about even to
    worse: after a move that keeps the game level there is no habit to break.

    Each distinct position and move is searched once however often it was played. If
    ``should_stop`` ends the search early, what was found so far is returned.
    """
    reached, played = _collect(sources, username, max_ply)
    repeated = [(key, games) for key, games in played.items() if len(games) >= min_count]
    # Most frequent first, so a search that is stopped early has done the useful part.
    repeated.sort(key=lambda item: -len(item[1]))
    before: Dict[Tuple[str, int], Tuple[int, str, List[chess.Move]]] = {}
    found = []
    for (epd, uci), games in repeated:
        if should_stop and should_stop():
            break
        board = games[0]["board"]
        move = chess.Move.from_uci(uci)
        judged = _judge(board, move, epd, engine, depth, before)
        if not _is_costly(judged, min_loss):
            continue
        judged = _judge(board, move, epd, engine, depth + CONFIRM_EXTRA_DEPTH, before)
        if not _is_costly(judged, min_loss):
            continue
        count = len(games)
        found.append(
            {
                "fen": board.fen(),
                "side": "white" if board.turn == chess.WHITE else "black",
                "move_number": board.fullmove_number,
                "moves_san": games[0]["path"],
                "move_uci": uci,
                "move_san": board.san(move),
                "count": count,
                "times_reached": reached[epd],
                **judged,
                "examples": [
                    {k: g[k] for k in ("url", "date", "opponent")} for g in games[:MAX_EXAMPLES]
                ],
            }
        )
    found.sort(key=lambda r: (-r["count"] * r["win_loss"], r["fen"], r["move_uci"]))
    return found


def _collect(
    sources: Sequence[GameSource], username: str, max_ply: int
) -> Tuple[Dict[str, int], Dict[Tuple[str, str], List[dict]]]:
    """(games reaching each position, games playing each move there), newest game first."""
    reached: Dict[str, int] = {}
    played: Dict[Tuple[str, str], List[dict]] = {}
    name = username.strip().casefold()
    seen_games = set()
    for source in sorted(sources, key=_when, reverse=True):
        headers = source.game.headers
        if headers.get("White", "").strip().casefold() == name:
            color, opponent = chess.WHITE, headers.get("Black", "?")
        elif headers.get("Black", "").strip().casefold() == name:
            color, opponent = chess.BLACK, headers.get("White", "?")
        else:
            continue
        board = source.game.board()
        if board.uci_variant != "chess" or board.chess960:
            continue
        url = _url(source)
        if url and url in seen_games:  # the same game given twice is not a habit
            continue
        seen_games.add(url)
        start = board.copy(stack=False)
        positions, moves = set(), set()
        for ply, move in enumerate(source.game.mainline_moves()):
            if ply >= max_ply:
                break
            if board.turn == color:
                epd = board.epd()
                if epd not in positions:
                    positions.add(epd)
                    reached[epd] = reached.get(epd, 0) + 1
                if (epd, move.uci()) not in moves:
                    moves.add((epd, move.uci()))
                    played.setdefault((epd, move.uci()), []).append(
                        {
                            "board": board.copy(stack=False),
                            "path": start.variation_san(board.move_stack) if ply else "",
                            "url": url,
                            "date": headers.get("Date", ""),
                            "opponent": opponent,
                        }
                    )
            board.push(move)
    return reached, played


def _judge(
    board: chess.Board,
    move: chess.Move,
    epd: str,
    engine: chess.engine.SimpleEngine,
    depth: int,
    before: Dict[Tuple[str, int], Tuple[int, str, List[chess.Move]]],
) -> Optional[dict]:
    """What the move costs, or None if there is nothing to learn from it."""
    limit = chess.engine.Limit(depth=depth, time=30)  # the time only matters if it hangs
    color = board.turn
    if (epd, depth) not in before:
        info = engine.analyse(board, limit, game=object())
        before[(epd, depth)] = (*scoring.score_for_color(info, color), scoring.pv_moves(info))
    cp_before, text_before, line = before[(epd, depth)]
    if not line or line[0] == move or cp_before < BADLY_LOST_CP:
        return None
    after = board.copy(stack=False)
    after.push(move)
    finished = scoring.terminal_score(after, color)
    if finished:
        cp_after, text_after = finished
    else:
        info = engine.analyse(after, limit, game=object())
        cp_after, text_after = scoring.score_for_color(info, color)
    line = line[:LINE_MOVES]
    return {
        "best_uci": line[0].uci(),
        "best_san": board.san(line[0]),
        "win_loss": round(scoring.win_loss(cp_before, cp_after), 1),
        "eval_before_cp": cp_before,
        "eval_after_cp": cp_after,
        "eval_before": text_before,
        "eval_after": text_after,
        "line_san": board.variation_san(line),
        "line_uci": " ".join(m.uci() for m in line),
    }


def _is_costly(judged: Optional[dict], min_loss: float) -> bool:
    if judged is None or judged["win_loss"] < min_loss:
        return False
    before, after = (
        notes.standing(judged[key]) for key in ("eval_before_cp", "eval_after_cp")
    )
    return before != after


def _url(source: GameSource) -> str:
    return str(source.raw_game.get("url") or source.game.headers.get("Link") or "")


def _when(source: GameSource) -> Tuple[int, str]:
    end = source.raw_game.get("end_time")
    headers = source.game.headers
    date = f"{headers.get('UTCDate', headers.get('Date', ''))} {headers.get('UTCTime', '')}"
    return (int(end) if isinstance(end, (int, float)) else 0, date)
