"""Coaching text built only from legal moves on the engine's lines.

Every sentence here is checked against the board before it is written: which piece
falls, on which square, to which move. When the lines do not show a clear reason the
note says less instead of guessing. No centipawns: the reader is a beginner.

A ``finding`` is any mapping with the ``MoveFinding`` field names, so CSV rows (all
strings) and library rows work alike.
"""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence

import chess

from blab import classify
from blab.classify import VALUES, Swing
from blab.models import CATEGORY_LABELS, MATE_THRESHOLD
from blab.scoring import mate_in, win_percent


# ---------- words ----------

def verdict_word(win: float) -> str:
    if win >= 75:
        return "winning"
    if win >= 58:
        return "better"
    if win > 42:
        return "about even"
    if win > 25:
        return "worse"
    return "losing"


def standing(cp: int) -> str:
    """How the game stands for the player, in a word or two."""
    return verdict_word(win_percent(cp))


def verdict(finding: Mapping) -> str:
    """How the move changed the game, for example "You were winning, now you are losing."."""
    before_cp, after_cp = _int(finding, "eval_before_cp"), _int(finding, "eval_after_cp")
    before = verdict_word(_float(finding, "win_before", win_percent(before_cp)))
    after = verdict_word(_float(finding, "win_after", win_percent(after_cp)))
    if before_cp >= MATE_THRESHOLD and after_cp <= -MATE_THRESHOLD:
        return "You had a forced checkmate, now you are getting checkmated."
    if before_cp >= MATE_THRESHOLD > after_cp:
        if after == "winning":
            return "You had a forced checkmate. You are still winning, but the game goes on."
        return f"You had a forced checkmate, now you are {after}."
    if after_cp <= -MATE_THRESHOLD and before != "losing":
        return f"You were {before}, now you are getting checkmated."
    if after_cp <= -MATE_THRESHOLD:
        return "You were already losing, and now it is checkmate by force."
    if before == "winning" and after == "better":
        return "You were winning, now you are only a little better."
    if before != after:
        return f"You were {before}, now you are {after}."
    if before == "about even":
        return "The game is still about even, but your position got worse."
    if before in ("losing", "worse"):
        return f"You were already {before}, and this made it harder."
    return f"You are still {before}, but by less than before."


def _name(piece: Optional[chess.PieceType]) -> str:
    return chess.piece_name(piece) if piece else "piece"


def _colour(color: chess.Color) -> str:
    return "White" if color == chess.WHITE else "Black"


def _join(words: Sequence[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def _count(pieces: Sequence[chess.PieceType]) -> str:
    """"a rook and two pawns", most valuable first."""
    words = []
    for piece in sorted(set(pieces), key=lambda p: (-VALUES[p], p)):
        number = list(pieces).count(piece)
        amount = {1: "a", 2: "two", 3: "three"}.get(number, str(number))
        words.append(f"{amount} {_name(piece)}{'' if number == 1 else 's'}")
    return _join(words)


# ---------- facts ----------

def _line(finding: Mapping, key: str, board: chess.Board, first: str = "") -> List[chess.Move]:
    """The legal start of a stored line. Falls back to its first move when it is empty."""
    moves: List[chess.Move] = []
    current = board.copy(stack=False)
    for uci in str(finding.get(key) or finding.get(first) or "").split():
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in current.legal_moves:
            break
        moves.append(move)
        current.push(move)
    return moves


def facts(finding: Mapping) -> Dict[str, object]:
    """Plain facts about a finding. Keys with nothing certain to say are left out."""
    result: Dict[str, object] = {}
    category = str(finding.get("category") or "positional_other")
    result["category"] = category
    result["category_label"] = CATEGORY_LABELS.get(category, category)
    result["verdict"] = verdict(finding)
    try:
        board = chess.Board(str(finding.get("fen") or ""))
        move = chess.Move.from_uci(str(finding.get("your_move_uci") or ""))
    except ValueError:
        return result
    if move not in board.legal_moves:
        return result

    user = board.turn
    cp_before, cp_after = _int(finding, "eval_before_cp"), _int(finding, "eval_after_cp")
    best_line = _line(finding, "pv_uci", board, "best_move_uci")
    after = board.copy(stack=False)
    after.push(move)
    reply_line = _line(finding, "reply_uci", after)
    best, reply = classify.swings(board, move, best_line, reply_line)

    result["you_play"] = _colour(user)
    result["your_move"] = board.san(move)
    result["phase"] = classify.game_phase(after, board.fullmove_number)
    if best_line:
        result["better_move"] = board.san(best_line[0])
        result["better_line"] = " ".join(step.san for step in best.steps[:5])
    if reply.steps:
        result["opponent_reply"] = reply.steps[0].san
        result["reply_line"] = " ".join(step.san for step in reply.steps[:5])

    result["what_happened"] = _what_happened(board, move, best, reply, category, cp_before, cp_after)
    result["better_idea"] = _better_idea(board, move, best, reply, category, cp_before)
    warning = _already_attacked(board, move, reply) if category in _LOSS_CATEGORIES else ""
    if warning:
        result["warning_sign"] = warning
    return {key: value for key, value in result.items() if value}


def note(finding: Mapping) -> str:
    """Two or three true sentences: what went wrong, the sign to notice, what was better."""
    known = facts(finding)
    parts = [known.get("what_happened"), known.get("warning_sign"), known.get("better_idea")]
    text = " ".join(str(part) for part in parts if part)
    return text or str(known["verdict"])


# ---------- sentences ----------

_LOSS_CATEGORIES = (
    "hung_piece",
    "allowed_fork",
    "allowed_pin_skewer",
    "allowed_discovered",
    "trade_counting_error",
)


def _what_happened(
    board: chess.Board,
    move: chess.Move,
    best: Swing,
    reply: Swing,
    category: str,
    cp_before: int,
    cp_after: int,
) -> str:
    after = board.copy(stack=False)
    after.push(move)
    san = board.san(move)
    if after.is_stalemate():
        return f"{san} leaves {_colour(after.turn)} with no legal move. That is stalemate, so the game is a draw."
    if after.is_insufficient_material():
        return f"After {san} neither side has enough pieces left to checkmate, so the game is a draw."
    if category == "missed_mate":
        return _mate_was_there(best, cp_before)
    if category in ("missed_free_capture", "missed_tactic"):
        return _missed(best) or _quiet(board, move, reply)
    if cp_after <= -MATE_THRESHOLD:
        return _getting_mated(san, reply, cp_after)
    if category in _LOSS_CATEGORIES or _drops_pawn(category, reply) or reply.promotes:
        lost = _loss(board, move, reply)
        if lost:
            return lost
    if category == "dropped_pawn" and classify.missed_pawn(best, cp_before):
        return _missed(best)
    return _quiet(board, move, reply)


def _drops_pawn(category: str, reply: Swing) -> bool:
    return category == "dropped_pawn" and classify.wins_pawn(reply)


def _getting_mated(san: str, reply: Swing, cp_after: int) -> str:
    if not reply.steps:
        return ""
    first = reply.steps[0]
    side = _colour(first.before.turn)
    if first.after.is_checkmate():
        return f"After {san}, {side} plays {first.san}, and that is checkmate."
    distance = abs(mate_in(cp_after) or 0)
    text = f"After {san}, {side} plays {first.san} and can force checkmate"
    if reply.steps[-1].after.is_checkmate() and len(reply.steps) <= 7:
        return f"{text}: {' '.join(step.san for step in reply.steps)}."
    return f"{text} in {distance} moves." if distance > 1 else f"{text}."


def _mate_was_there(best: Swing, cp_before: int) -> str:
    if not best.steps:
        return ""
    first = best.steps[0]
    if first.after.is_checkmate():
        return f"{first.san} was checkmate on the spot."
    distance = mate_in(cp_before) or 0
    text = f"{first.san} would have forced checkmate"
    if best.steps[-1].after.is_checkmate() and len(best.steps) <= 7:
        return f"{text}: {' '.join(step.san for step in best.steps)}."
    return f"{text} in {distance} moves." if distance > 1 else f"{text}."


def _loss(board: chess.Board, move: chess.Move, reply: Swing) -> str:
    """"After Ke7, White plays Qf7+ and wins your knight on e4." """
    if not reply.soon:
        return ""
    san = board.san(move)
    side = _colour(reply.steps[0].before.turn)
    event = reply.steps[reply.event]
    after = reply.steps[0].before
    if reply.piece is None:
        if reply.event == 0:
            return f"After {san}, {side} plays {event.san} and gets a new {_name(event.move.promotion)}."
        return (
            f"After {san}, {side} can push a pawn through: "
            f"{_moves(reply, reply.event)} gives them a new {_name(event.move.promotion)}."
        )

    if classify.is_bad_trade(board, move, reply):
        return _bad_trade(board, move, reply, side)

    prize = _prize(reply, after, "your")
    first = reply.steps[0].san
    if reply.event == 0:
        return f"After {san}, {side} plays {first} and wins {prize}."
    if reply.mechanism:
        tactic = reply.steps[reply.mechanism_ply].san
        lead = f"plays {tactic}" if reply.mechanism_ply == 0 else f"plays {first} and then {tactic}"
        return f"After {san}, {side} {lead}, {_mechanism(reply, 'your')}, and wins {prize}."
    if reply.event == 2:
        return f"After {san}, {side} plays {first} and wins {prize} next: {_moves(reply, 2)}."
    return f"After {san}, {side} plays {first} and wins {prize} a few moves later: {_moves(reply, reply.event)}."


def _prize(swing: Swing, start: chess.Board, owner: str) -> str:
    """What is won, and for what: "your queen on g4 for a knight"."""
    if swing.given and sum(VALUES[p] for p in swing.given) >= VALUES[swing.piece]:
        # Naming one piece would make it sound like a bad deal: tell all of it.
        return f"{_count(swing.won)}{_price(swing)}"
    return f"{_victim(swing, start, owner)}{_price(swing)}"


def _victim(swing: Swing, start: chess.Board, owner: str) -> str:
    """"your knight on e4"."""
    text = f"{owner} {_name(swing.piece)}"
    loser = not swing.steps[swing.event].before.turn
    if start.piece_type_at(swing.square) == swing.piece and start.color_at(swing.square) == loser:
        text += f" on {chess.square_name(swing.square)}"
    return text


def _price(swing: Swing) -> str:
    """What the winner gives back along the line."""
    return f" for {_count(swing.given)}" if swing.given else ""


def _moves(swing: Swing, last: int) -> str:
    return " ".join(step.san for step in swing.steps[: last + 1])


def _bad_trade(board: chess.Board, move: chess.Move, reply: Swing, side: str) -> str:
    square = chess.square_name(move.to_square)
    exchange = reply.steps[: reply.settled]
    lost = [s.captured for s in exchange if s.captured and s.before.turn != board.turn]
    won = [classify.walk(board, [move])[0].captured]
    won += [s.captured for s in exchange if s.captured and s.before.turn == board.turn]
    line = " ".join([board.san(move)] + [s.san for s in exchange])
    return (
        f"The captures on {square} do not add up: after {line} "
        f"you gave {_count(lost)} and got {_count(won)}."
    )


def _mechanism(swing: Swing, owner: str) -> str:
    board = swing.steps[swing.mechanism_ply].after
    names = [
        f"{owner} {_name(board.piece_type_at(square))}"
        + ("" if board.piece_type_at(square) == chess.KING else f" on {chess.square_name(square)}")
        for square in swing.targets
    ]
    if swing.mechanism == "fork":
        return f"attacking {_join(names)} at once"
    if swing.mechanism == "skewer":
        return f"attacking {names[0]} with {names[1]} right behind it"
    if swing.mechanism == "pin":
        return f"with {names[0]} pinned to {names[1]}"
    if len(names) == 2:
        return f"uncovering a check while the moved piece attacks {names[1]}"
    if board.piece_type_at(swing.targets[0]) == chess.KING:
        return "uncovering a check"
    return f"uncovering an attack on {names[0]}"


def _missed(best: Swing) -> str:
    if not best.soon:
        return ""
    event = best.steps[best.event]
    first = best.steps[0]
    if best.piece is None:
        return f"{_moves(best, best.event)} would have given you a new {_name(event.move.promotion)}."
    opponent = _colour(not first.before.turn)
    prize = _prize(best, first.before, "the")
    if best.event == 0 and best.won == [best.piece]:
        victim, price = _victim(best, first.before, "the"), _price(best)
        free = " for free" if best.free else ""
        return f"{opponent} had left {victim} for you: {first.san} takes it{price or free}."
    if best.mechanism and best.mechanism_ply == 0:
        how = _mechanism(best, "the")
        return f"{first.san} was a chance, {how}: after {_moves(best, best.event)} you win {prize}."
    return f"There was a chance to win {prize}: {_moves(best, best.event)}."


def _better_idea(
    board: chess.Board, move: chess.Move, best: Swing, reply: Swing, category: str, cp_before: int
) -> str:
    """The better move, with a reason only when the board proves one."""
    if not best.steps or category in ("missed_mate", "missed_free_capture", "missed_tactic"):
        return ""
    first = best.steps[0]
    if first.move == move:
        return ""
    if category == "dropped_pawn" and not _drops_pawn(category, reply):
        return ""  # the missed pawn already named the better move
    if first.after.is_checkmate():
        return f"{first.san} was checkmate."
    if cp_before >= MATE_THRESHOLD:
        return f"{first.san} would have forced checkmate."
    same_capture = first.move.to_square == move.to_square
    if best.event == 0 and best.piece is not None and best.won == [best.piece] and not same_capture:
        return f"Better was {first.san}, which wins a {_name(best.piece)}{_price(best)}."
    if category in _LOSS_CATEGORIES or category == "dropped_pawn":
        return f"Better was {first.san}{_saves(board, first, reply)}."
    if first.before.is_castling(first.move):
        return f"Better was to castle with {first.san}."
    return f"Better was {first.san}{_threatens(board, first)}."


def _threatens(board: chess.Board, first: classify.Step) -> str:
    """Name a new threat the better move makes, if it makes one."""
    square = first.move.to_square
    old = set(board.attacks(first.move.from_square))
    targets = [t for t in classify.fork_targets(first.after, square) if t not in old]
    if not targets or first.after.is_attacked_by(first.after.turn, square):
        return ""  # an attacker that can be taken threatens less than it seems to
    names = [
        "the king" if first.after.piece_type_at(t) == chess.KING
        else f"the {_name(first.after.piece_type_at(t))} on {chess.square_name(t)}"
        for t in targets
    ]
    return f", attacking {_join(names)}"


def _saves(board: chess.Board, first: classify.Step, reply: Swing) -> str:
    """Say how the better move saves the piece that fell, if it plainly does."""
    if reply.piece is None or reply.square is None:
        return ""
    user = board.turn
    if board.piece_type_at(reply.square) != reply.piece or board.color_at(reply.square) != user:
        return ""
    if first.move.from_square == reply.square and reply.piece != chess.PAWN:
        safe = not first.after.is_attacked_by(not user, first.move.to_square)
        return f", moving the {_name(reply.piece)} to a safe square" if safe else ""
    guards = set(first.after.attackers(user, reply.square)) - set(board.attackers(user, reply.square))
    if first.move.to_square in guards and reply.event == 0:
        return f", which protects the {_name(reply.piece)}"
    return ""


def _already_attacked(board: chess.Board, move: chess.Move, reply: Swing) -> str:
    """Point out a threat that was on the board before the move: the habit to build."""
    if reply.event is None or reply.square is None or reply.piece is None:
        return ""
    user = board.turn
    if reply.event != 0 or move.to_square == reply.square or board.is_check():
        return ""
    waiting = board.copy(stack=False)
    waiting.push(chess.Move.null())
    capture = reply.steps[0].move
    if capture not in waiting.legal_moves or not waiting.is_capture(capture):
        return ""
    if waiting.piece_type_at(reply.square) != reply.piece:
        return ""
    if board.attackers(user, reply.square) and not reply.steps[0].before.attackers(user, reply.square):
        return f"The {_name(reply.piece)} was already under attack, and your move took away its protection."
    return f"The {_name(reply.piece)} was already under attack before your move."


def _quiet(board: chess.Board, move: chess.Move, reply: Swing) -> str:
    san = board.san(move)
    answer = ""
    if reply.steps:
        answer = f" {_colour(not board.turn)}'s best answer is {reply.steps[0].san}."
    king_moved = board.piece_type_at(move.from_square) == chess.KING and not board.is_castling(move)
    if king_moved and board.has_castling_rights(board.turn):
        return f"{san} gives up the right to castle.{answer}"
    return f"{san} makes your position worse.{answer}"


# ---------- used by the grader ----------

def punishment(
    board: chess.Board, move: chess.Move, reply_line: Sequence[chess.Move], cp_after: int
) -> str:
    """Why a wrong answer is wrong, without naming the right one. Empty if not provable.

    The page shows only the opponent's first move, so only what falls to that move or the
    next one is named.
    """
    _, reply = classify.swings(board, move, [], reply_line)
    side = _colour(not board.turn)
    if cp_after <= -MATE_THRESHOLD:
        if reply.steps and reply.steps[0].after.is_checkmate():
            return f"This lets {side} checkmate you right away."
        return f"This lets {side} force checkmate."
    after = board.copy(stack=False)
    after.push(move)
    if after.is_stalemate():
        return "That is stalemate: the game would end in a draw."
    if reply.event is None or reply.event > 2:
        return ""
    if min(len(reply.won), len(reply.given)) > 1 and sum(VALUES[p] for p in reply.given) >= VALUES.get(reply.piece, 0):
        return ""  # a list of pieces on both sides explains nothing
    then = f"play {reply.steps[0].san} and then " if reply.event else ""
    if reply.piece is None:
        return f"This lets {side} {then}get a new {_name(reply.steps[reply.event].move.promotion)}."
    return f"This lets {side} {then}win {_prize(reply, after, 'your')}."


def _int(finding: Mapping, key: str) -> int:
    try:
        return int(float(finding.get(key) or 0))
    except (TypeError, ValueError):
        return 0


def _float(finding: Mapping, key: str, default: float) -> float:
    value = finding.get(key)
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default
