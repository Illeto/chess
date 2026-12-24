"""Win chances, mate encoding, severity and grading: every number the app judges by.

Evaluations are always from the mover's own side. Losses are measured in win-chance
points (0-100), not centipawns, because three pawns matter a lot at equality and
hardly at all when already a queen up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import chess
import chess.engine

from blab.models import MATE_SCORE, MATE_THRESHOLD, AnalysisSettings

CP_CLAMP = 1000
SHORT_MATE = 3  # missing a mate this short always matters, however winning you still are
GRADE_TOLERANCE = 5.0  # win-chance points a move may cost and still be a right answer
MATE_LOOK_CP = 800  # this far ahead without a mate in sight, look deeper before denying one
MATE_LOOK_DEPTH = 6
MATE_LOOK_SECONDS = 5.0


def win_percent(cp: int) -> float:
    """Chance of winning (0-100) for an evaluation, using Lichess's curve."""
    clamped = max(-CP_CLAMP, min(CP_CLAMP, cp))
    return 100.0 / (1.0 + math.exp(-0.00368208 * clamped))


def win_loss(cp_before: int, cp_after: int) -> float:
    return max(0.0, win_percent(cp_before) - win_percent(cp_after))


def mate_in(cp: int) -> Optional[int]:
    """Moves to mate: positive when we mate, negative when we get mated, else None."""
    if cp >= MATE_THRESHOLD:
        return MATE_SCORE - cp
    if cp <= -MATE_THRESHOLD:
        return -(MATE_SCORE + cp)
    return None


def has_short_mate(cp: int) -> bool:
    return cp >= MATE_SCORE - SHORT_MATE


def missed_short_mate(cp_before: int, cp_after: int) -> bool:
    """A forced mate in three or less was thrown away (a slower mate is not a miss)."""
    return has_short_mate(cp_before) and cp_after < MATE_THRESHOLD


def format_cp(cp: int) -> str:
    return f"{cp / 100:+.2f}"


def score_for_color(info: Dict[str, object], color: chess.Color) -> Tuple[int, str]:
    pov_score = info.get("score")
    if not isinstance(pov_score, chess.engine.PovScore):
        return 0, "?"
    score = pov_score.pov(color)
    mate = score.mate()
    if mate is not None:
        # Mate distance is kept so that mate in 1 beats mate in 4. A plain sign test
        # cannot tell "mate given" from "mated" (both are 0), so compare scores.
        won = score > chess.engine.Cp(0)
        distance = abs(mate)
        return (MATE_SCORE - distance if won else distance - MATE_SCORE), (
            f"M{'+' if won else '-'}{distance}"
        )
    cp = int(score.score() or 0)
    return cp, format_cp(cp)


def terminal_score(board: chess.Board, color: chess.Color) -> Optional[Tuple[int, str]]:
    """Score of a finished game, which an engine cannot search. None if still going."""
    outcome = board.outcome(claim_draw=False)
    if outcome is None:
        return None
    if outcome.winner is None:
        return 0, "draw"
    return (MATE_SCORE, "M+0") if outcome.winner == color else (-MATE_SCORE, "M-0")


def severity(cp_before: int, cp_after: int, settings: AnalysisSettings) -> Optional[str]:
    """inaccuracy | mistake | blunder, or None when the move cost too little to mention."""
    loss = win_loss(cp_before, cp_after)
    if loss >= settings.blunder:
        return "blunder"
    if loss >= settings.mistake or missed_short_mate(cp_before, cp_after):
        return "mistake"
    if loss >= settings.inaccuracy:
        return "inaccuracy"
    return None


def pv_moves(info: Dict[str, object], limit: Optional[int] = None) -> List[chess.Move]:
    pv = info.get("pv")
    return list(pv[:limit]) if isinstance(pv, (list, tuple)) else []


@dataclass
class Grade:
    correct: bool
    verdict: str  # plain words; never names the right move
    win_drop: float = 0.0
    refutation_san: str = ""  # the opponent's best answer to a wrong move
    refutation_uci: str = ""


def _after_move(
    board: chess.Board,
    move: chess.Move,
    engine: chess.engine.SimpleEngine,
    limit: chess.engine.Limit,
) -> Tuple[int, List[chess.Move]]:
    """(evaluation for the player who made the move, opponent's best line)."""
    after = board.copy(stack=False)
    after.push(move)
    finished = terminal_score(after, board.turn)
    if finished:
        return _count_this_move(finished[0]), []
    # A new game token clears the hash, so the same answer always gets the same grade.
    info = engine.analyse(after, limit, game=object())
    return _count_this_move(score_for_color(info, board.turn)[0]), pv_moves(info)


def _count_this_move(cp: int) -> int:
    """After our move, 'mate in N' needs N more moves: from before it, that is N + 1."""
    return cp - 1 if cp >= MATE_THRESHOLD else cp


def mate_look(
    best_cp: int, move_cp: int, limit: Optional[chess.engine.Limit]
) -> Optional[chess.engine.Limit]:
    """How deep to look again when a move may still force checkmate although the search does
    not show it; None when there is no need. With mate in one only mate now will do."""
    if not has_short_mate(best_cp) or mate_in(best_cp) == 1 or limit is None or not limit.depth:
        return None
    if not MATE_LOOK_CP <= move_cp < MATE_THRESHOLD:
        return None
    return chess.engine.Limit(depth=limit.depth + MATE_LOOK_DEPTH, time=MATE_LOOK_SECONDS)


def grade_move(
    board: chess.Board,
    move: chess.Move,
    best_uci: str,
    engine: Optional[chess.engine.SimpleEngine],
    limit: chess.engine.Limit,
    tolerance: float = GRADE_TOLERANCE,
) -> Grade:
    """Is ``move`` a right answer here?

    The saved best move always is. Anything else is compared with it by searching both
    resulting positions the same way, so the two numbers are comparable. ``tolerance`` is
    how many win-chance points it may cost.
    """
    if move not in board.legal_moves:
        return Grade(False, "That move is not legal here.", 100.0)
    if best_uci and move.uci() == best_uci:
        return Grade(True, "The best move.")
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return Grade(True, "Checkmate!")
    if engine is None:
        return Grade(False, "Not the move we were looking for.")

    move_cp, reply = _after_move(board, move, engine, limit)
    best = _legal(board, best_uci)
    if best is not None:
        best_cp, _ = _after_move(board, best, engine, limit)
    else:
        best_cp = score_for_color(engine.analyse(board, limit, game=object()), board.turn)[0]

    short_mate = has_short_mate(best_cp)
    deeper = mate_look(best_cp, move_cp, limit)
    if deeper:
        deep_cp, deep_reply = _after_move(board, move, engine, deeper)
        if deep_cp >= MATE_THRESHOLD:
            move_cp, reply = deep_cp, deep_reply

    drop = win_loss(best_cp, move_cp)
    if short_mate and move_cp >= MATE_THRESHOLD and mate_in(best_cp) != 1:
        return Grade(True, "Also good: this forces checkmate too.", drop)
    if drop <= tolerance and not short_mate:
        return Grade(True, "Also good.", drop)

    if drop > tolerance:
        verdict = _wrong(board, move, reply, move_cp)
    elif mate_in(best_cp) == 1:
        verdict = "Still winning, but there is checkmate in one move here."
    else:
        verdict = "Still winning, but there is a quicker way: a forced checkmate."
    return Grade(
        False,
        verdict,
        drop,
        after.san(reply[0]) if reply else "",
        reply[0].uci() if reply else "",
    )


def _legal(board: chess.Board, uci: str) -> Optional[chess.Move]:
    try:
        move = chess.Move.from_uci(uci or "")
    except ValueError:
        return None
    return move if move in board.legal_moves else None


def _wrong(board: chess.Board, move: chess.Move, reply: List[chess.Move], move_cp: int) -> str:
    from blab import notes  # notes words evaluations with this module's numbers

    return notes.punishment(board, move, reply, move_cp) or "There is a clearly better move here."
