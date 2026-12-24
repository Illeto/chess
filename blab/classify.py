"""Name the cause of a flagged move from what the engine's lines win or lose.

Two questions are asked of the board, in this order: what material changes hands along
the opponent's best reply and along the player's best line, and only then by which
mechanism (fork, pin, ...). A pattern that wins nothing is never named: asking the
board for patterns first is what made earlier labels wrong about half the time.

``read_line`` is shared with ``notes.py``, so labels and coaching text cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import chess

from blab.models import CATEGORIES, CATEGORY_LABELS, MATE_THRESHOLD  # noqa: F401 (re-exported)
from blab.scoring import has_short_mate, mate_in, win_loss

VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}
SLIDERS = (chess.BISHOP, chess.ROOK, chess.QUEEN)
ALREADY_LOST_CP = -500
# Checked against deeper searches: what falls within a few moves nearly always really falls,
# what falls later is a coin toss. So a line is read this far to see how the captures end ...
LINE_PLIES = 10
SOON_PLY = 4  # ... but only a piece that falls by here (the opponent's third move) is named,
SOON_PAWN_PLY = 2  # and a pawn by here. Plies count from 0.
STEEP_DROP = 20  # winning chances lost from which even a small loss of material is the reason
MISSED_PAWN_CP = 50  # a pawn that takes a move to win must show in the evaluation too


@dataclass
class Step:
    """One half-move of a line, with the material it moves."""

    before: chess.Board
    after: chess.Board
    move: chess.Move
    san: str
    captured: Optional[chess.PieceType] = None
    captured_square: Optional[chess.Square] = None
    gain: int = 0  # captured value plus promotion value


@dataclass
class Swing:
    """What one side ("the gainer") nets along a line, and how."""

    steps: List[Step] = field(default_factory=list)
    net: int = 0  # settled material the gainer comes out ahead by
    event: Optional[int] = None  # ply that wins it for good
    settled: int = 0  # number of plies until nothing more is given back
    piece: Optional[chess.PieceType] = None  # what falls at the event (None: promotion)
    square: Optional[chess.Square] = None  # where that piece stood when the line began
    # Everything taken by each side up to ``settled``, with equal trades crossed out.
    won: List[chess.PieceType] = field(default_factory=list)
    given: List[chess.PieceType] = field(default_factory=list)
    free: bool = False  # nothing beyond ``given`` comes back later on the line
    mechanism: str = ""  # fork | pin | skewer | discoveredAttack | ""
    mechanism_ply: int = 0
    targets: List[chess.Square] = field(default_factory=list)  # squares the mechanism hits
    promotes: bool = False

    @property
    def serious(self) -> bool:
        """More than a pawn: two points, or a piece for which only pawns come back soon."""
        if not self.soon:
            return False
        if self.net >= 2:
            return True
        return (
            self.piece is not None
            and VALUES[self.piece] >= 3
            and all(piece == chess.PAWN for piece in self.given)
        )

    @property
    def soon(self) -> bool:
        """Does it happen early enough on the line to be believed, and to be seen?"""
        if self.event is None:
            return False
        return self.event <= (SOON_PAWN_PLY if self.piece == chess.PAWN else SOON_PLY)

    @property
    def only_pawns(self) -> bool:
        return self.event is not None and self.piece == chess.PAWN


@dataclass
class Classification:
    category: str
    motifs: List[str]
    phase: str
    lost_piece: str = ""
    lost_square: str = ""
    material_lost: int = 0
    material_missed: int = 0


# ---------- reading a line ----------

def walk(board: chess.Board, moves: Sequence[chess.Move]) -> List[Step]:
    """Play the legal part of ``moves``, noting captures and promotions."""
    steps: List[Step] = []
    current = board.copy(stack=False)
    for move in moves:
        if move not in current.legal_moves:
            break
        san = current.san(move)
        captured = square = None
        if current.is_capture(move):
            square = move.to_square
            if current.is_en_passant(move):
                square = chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
            captured = current.piece_type_at(square)
        gain = VALUES[captured] if captured else 0
        if move.promotion:
            gain += VALUES[move.promotion] - VALUES[chess.PAWN]
        after = current.copy(stack=False)
        after.push(move)
        steps.append(Step(current, after, move, san, captured, square, gain))
        current = after
    return steps


def read_line(
    board: chess.Board,
    moves: Sequence[chess.Move],
    gainer: chess.Color,
    played: Optional[Step] = None,
) -> Swing:
    """Settled material ``gainer`` nets along the line, and the capture that wins it.

    ``played`` is the move that led to ``board``; what it captured counts against the
    gainer, so answering a capture with an equal one wins nothing.
    """
    steps = walk(board, moves[:LINE_PLIES])
    totals = [-played.gain if played else 0]
    swing = Swing(steps=steps, net=totals[0])
    for step in steps:
        totals.append(totals[-1] + (step.gain if step.before.turn == gainer else -step.gain))
    quiet = [i for i in range(1, len(steps) + 1) if _is_quiet(steps, i)]
    if not quiet:
        return swing
    swing.net = totals[quiet[-1]]
    if swing.net < 1:
        return swing

    # The event is the first capture after which the gain is never fully given back.
    need = min(2, swing.net)
    for ply, step in enumerate(steps):
        if step.before.turn != gainer or not step.gain:
            continue
        later = [i for i in quiet if i > ply]
        if later and all(totals[i] >= need for i in later):
            swing.event = ply
            # Follow the line until what comes back is counted too. A pawn that changes
            # hands much later is not part of the price.
            swing.settled = next(i for i in later if totals[i] <= swing.net + 1 or i == later[-1])
            swing.free = totals[swing.settled] <= swing.net
            _settle_accounts(swing, gainer, played)
            _find_mechanism(swing)
            break
    return swing


def _settle_accounts(swing: Swing, gainer: chess.Color, played: Optional[Step]) -> None:
    """Cross out equal trades, then make the most valuable piece left over the event,
    looking first at what falls soon.

    In "queen takes queen, rook takes queen, bishop takes knight" the knight is what was
    won, not the queen.
    """
    window = list(enumerate(swing.steps[: swing.settled]))
    if played:
        window.insert(0, (-1, played))
    won, given = [], []
    promotion = None
    for ply, step in window:
        ours = step.before.turn == gainer
        if step.captured:
            (won if ours else given).append((step.captured, ply))
        if step.move.promotion and ours:
            promotion = ply if promotion is None else promotion
        elif step.move.promotion:
            given.append((step.move.promotion, ply))

    def cross_out(item, match) -> None:
        won.remove(item)
        given.remove(match)

    # First captures answered at once on the same square, latest first ...
    squares = {ply: step.captured_square for ply, step in window}
    for item in sorted(won, key=lambda item: -item[1]):
        match = next(
            (
                other
                for other in given
                if abs(other[1] - item[1]) == 1
                and squares[other[1]] == squares[item[1]]
                and VALUES[other[0]] == VALUES[item[0]]
            ),
            None,
        )
        if match:
            cross_out(item, match)
    # ... then the same or an equal piece anywhere, keeping the event as long as possible.
    won.sort(key=lambda item: (item[1] == swing.event, item[1]))
    all_won, all_given = list(won), list(given)
    for same in (lambda a, b: a == b, lambda a, b: VALUES[a] == VALUES[b]):
        for item in list(won):
            match = next((other for other in given if same(other[0], item[0])), None)
            if match:
                cross_out(item, match)
    if swing.event <= SOON_PLY and not any(ply <= SOON_PLY for _, ply in won):
        # What fell first was only matched by an equal piece much later: tell the whole deal.
        won, given = all_won, all_given
    swing.won = [piece for piece, _ in won]
    swing.given = [piece for piece, _ in given]
    if promotion is not None:
        swing.promotes = True
        swing.event = promotion
        return
    if not won:
        swing.event = None
        return
    swing.piece, swing.event = max(
        won,
        key=lambda item: (item[1] <= SOON_PLY, VALUES[item[0]], -item[1]),
    )
    swing.square = trace_back(swing.steps, swing.event, swing.steps[swing.event].captured_square)


def _is_quiet(steps: List[Step], index: int) -> bool:
    """Is the exchange over after ``index`` plies of the line?"""
    if index < len(steps):
        return steps[index].gain == 0
    last = steps[-1]
    if last.after.is_game_over() or not last.gain:
        return True
    # The stored line stops on a capture: only trust it if nothing can take back.
    return not any(m.to_square == last.move.to_square for m in last.after.legal_moves)


def trace_back(steps: List[Step], ply: int, square: chess.Square) -> chess.Square:
    """Where the piece standing on ``square`` before ``ply`` stood when the line began."""
    for step in reversed(steps[:ply]):
        square = _origin(step, square)
    return square


def _origin(step: Step, square: chess.Square) -> chess.Square:
    if step.move.to_square == square:
        return step.move.from_square
    if step.before.is_castling(step.move):
        rank = chess.square_rank(step.move.from_square)
        short = step.before.is_kingside_castling(step.move)
        if square == chess.square(5 if short else 3, rank):
            return chess.square(7 if short else 0, rank)
    return square


# ---------- mechanisms ----------

def _find_mechanism(swing: Swing) -> None:
    """Name the tactic that wins the material, if the winning capture is its follow-up."""
    steps, event = swing.steps, swing.event
    if not event or swing.piece in (None, chess.PAWN):  # event 0 is a plain capture
        return
    capture = steps[event]
    for ply in range(event % 2, event, 2):
        # A later move only counts if everything before it was forcing.
        if ply > 2 or event - ply > 4:
            continue
        if ply and not (steps[0].gain or steps[0].after.is_check()):
            continue
        victim = _square_after(steps, ply, event, capture.captured_square)
        capturer = _square_after(steps, ply, event, capture.move.from_square)
        for name, test in (("skewer", _skewer), ("fork", _fork), ("discoveredAttack", _discovered), ("pin", _pin)):
            targets = test(steps, ply, event, victim, capturer)
            if targets:
                swing.mechanism, swing.mechanism_ply, swing.targets = name, ply, targets
                return


def _square_after(steps: List[Step], ply: int, event: int, square: chess.Square) -> chess.Square:
    """Where the piece on ``square`` just before ``event`` stood right after ``ply``."""
    for step in reversed(steps[ply + 1 : event]):
        square = _origin(step, square)
    return square


def fork_targets(board: chess.Board, square: chess.Square) -> List[chess.Square]:
    """Enemy pieces the piece on ``square`` really threatens: the king, anything worth
    more than itself, or an unprotected piece. Pawns do not count."""
    piece = board.piece_at(square)
    if piece is None:
        return []
    targets = []
    for target in board.attacks(square):
        other = board.piece_at(target)
        if other is None or other.color == piece.color or other.piece_type == chess.PAWN:
            continue
        if (
            other.piece_type == chess.KING
            or VALUES[other.piece_type] > VALUES[piece.piece_type] > 0
            or not board.attackers(other.color, target)
        ):
            targets.append(target)
    return targets


def _fork(steps: List[Step], ply: int, event: int, victim: int, capturer: int) -> List[int]:
    step = steps[ply]
    if capturer != step.move.to_square:
        return []
    targets = fork_targets(step.after, capturer)
    return targets if len(targets) >= 2 and victim in targets else []


def _behind(board: chess.Board, slider: chess.Square, front: chess.Square) -> Optional[chess.Square]:
    """First piece behind ``front`` on the line from ``slider`` through it."""
    piece = board.piece_at(slider)
    if piece is None or piece.piece_type not in SLIDERS or front not in board.attacks(slider):
        return None
    file_step = _sign(chess.square_file(front) - chess.square_file(slider))
    rank_step = _sign(chess.square_rank(front) - chess.square_rank(slider))
    file, rank = chess.square_file(front) + file_step, chess.square_rank(front) + rank_step
    while 0 <= file <= 7 and 0 <= rank <= 7:
        square = chess.square(file, rank)
        if board.piece_at(square):
            return square
        file, rank = file + file_step, rank + rank_step
    return None


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _skewer(steps: List[Step], ply: int, event: int, victim: int, capturer: int) -> List[int]:
    """The front piece steps aside and the one behind it falls to the same attacker."""
    step = steps[ply]
    if capturer != step.move.to_square or event != ply + 2:
        return []
    front = steps[ply + 1].move.from_square
    if _behind(step.after, capturer, front) != victim:
        return []
    front_type = step.after.piece_type_at(front)
    if front_type != chess.KING and VALUES[front_type] < VALUES[step.after.piece_type_at(victim)]:
        return []
    return [front, victim]


def _discovered(steps: List[Step], ply: int, event: int, victim: int, capturer: int) -> List[int]:
    step = steps[ply]
    moved = step.move.to_square
    side = step.before.turn

    def unveiled(slider: chess.Square, target: chess.Square) -> bool:
        piece = step.after.piece_at(slider)
        return (
            piece is not None
            and piece.color == side
            and piece.piece_type in SLIDERS
            and slider != moved
            and target in step.after.attacks(slider)
            and target not in step.before.attacks(slider)
            and step.move.from_square in chess.SquareSet.between(slider, target)
        )

    if unveiled(capturer, victim):
        return [victim]
    if capturer == moved and step.after.is_check():
        king = step.after.king(not side)
        if any(unveiled(checker, king) for checker in step.after.checkers()):
            return [king, victim] if victim in step.after.attacks(moved) else [king]
    return []


def _pin(steps: List[Step], ply: int, event: int, victim: int, capturer: int) -> List[int]:
    """The victim could not leave because of what stands behind it, and is taken there."""
    step = steps[ply]
    board = step.after
    if steps[event].captured_square != victim:
        return []
    if any(s.move.from_square == victim for s in steps[ply + 1 : event]):
        return []
    side = step.before.turn
    moved = step.move.to_square
    for slider in board.attackers(side, victim):
        behind = _behind(board, slider, victim)
        if behind is None or board.color_at(behind) == side:
            continue
        behind_type = board.piece_type_at(behind)
        if behind_type != chess.KING and VALUES[behind_type] <= max(
            VALUES[board.piece_type_at(victim)], VALUES[board.piece_type_at(slider)]
        ):
            continue
        # The move must create the pin or bring a new attacker to the pinned piece.
        if slider == moved or victim in board.attacks(moved):
            return [victim, behind]
    return []


# ---------- the verdict ----------

def classify(
    board: chess.Board,
    your_move: chess.Move,
    best_line: Sequence[chess.Move],
    reply_line: Sequence[chess.Move],
    cp_before: int,
    cp_after: int,
) -> Classification:
    """Category, motifs and facts for a move played from ``board``."""
    best, reply = swings(board, your_move, best_line, reply_line)
    after = board.copy(stack=False)
    after.push(your_move)
    result = Classification(
        category="positional_other",
        motifs=[],
        phase=game_phase(after, board.fullmove_number),
        material_lost=max(0, reply.net),
        material_missed=max(0, best.net),
    )
    # What the move itself cost: a piece that falls in the best line too was already gone.
    # Another loss on the best line does not make this one free.
    cost = reply.net + best.net
    gone = best.net < 0 and _falls_anyway(board, your_move, best_line, reply)
    lost_cost = cost if gone else reply.net + max(0, best.net)
    # Two pieces for a rook, or the queen for a rook and a bishop: one point, but it shows.
    uneven = (
        reply.soon
        and reply.net >= 1
        and VALUES.get(reply.piece, 0) >= 3
        and win_loss(cp_before, cp_after) >= STEEP_DROP
    )
    lost = (reply.serious or uneven) and lost_cost >= min(2, reply.net)
    # Taking the same piece the wrong way is not missing it.
    took_it = (
        best.event == 0
        and board.is_capture(your_move)
        and best.steps[0].move.to_square == your_move.to_square
    )
    missed = best.serious and not took_it and cost >= min(2, best.net)
    if reply.soon and reply.piece and lost_cost >= 1:
        result.lost_piece = chess.piece_name(reply.piece)
        if after.piece_type_at(reply.square) == reply.piece:
            result.lost_square = chess.square_name(reply.square)

    if cp_after <= -MATE_THRESHOLD and cp_before > ALREADY_LOST_CP:
        result.category = "walked_into_mate"
        result.motifs = mate_motifs(reply.steps, abs(mate_in(cp_after) or 0))
        return result
    if has_short_mate(cp_before) and cp_after < MATE_THRESHOLD:
        result.category = "missed_mate"
        result.motifs = mate_motifs(best.steps, mate_in(cp_before) or 0)
        return result
    if lost and reply.piece is not None and not reply.only_pawns:
        result.category, result.motifs = _name_loss(board, your_move, reply)
        return result
    if missed and not best.only_pawns:
        result.motifs = [best.mechanism] if best.mechanism else []
        if best.promotes:
            result.motifs.append("promotion")
        if best.event == 0 and best.piece is not None:
            result.category = "missed_free_capture"
            result.motifs.append("hangingPiece")
        else:
            result.category = "missed_tactic"
        return result
    if lost and reply.promotes:  # nothing was taken: the opponent gets a new queen
        result.motifs = ["promotion"]
        return result
    if cp_before >= MATE_THRESHOLD > cp_after and win_loss(cp_before, cp_after) >= 10:
        # A long mate is only the story when no simpler one fits.
        result.category = "missed_mate"
        result.motifs = ["mate"]
        return result
    if (lost_cost >= 1 and wins_pawn(reply)) or (cost >= 1 and missed_pawn(best, cp_before)):
        result.category = "dropped_pawn"
    return result


def _falls_anyway(
    board: chess.Board, your_move: chess.Move, best_line: Sequence[chess.Move], reply: Swing
) -> bool:
    """Does the piece the opponent wins after ``your_move`` fall just as soon after the best
    move?"""
    if reply.square is None:
        return False
    fate = read_line(board, best_line, not board.turn)
    before = your_move.from_square if reply.square == your_move.to_square else reply.square
    return fate.square == before and fate.event <= SOON_PLY + 1


def wins_pawn(swing: Swing) -> bool:
    """A pawn (or two) falls soon enough for the move to be the reason."""
    return swing.only_pawns and swing.soon


def missed_pawn(best: Swing, cp_before: int) -> bool:
    """Was there a pawn to win? A pawn the opponent only offers later on the line, in a
    level position, was not."""
    return wins_pawn(best) and (best.event == 0 or cp_before >= MISSED_PAWN_CP)


def swings(
    board: chess.Board,
    your_move: chess.Move,
    best_line: Sequence[chess.Move],
    reply_line: Sequence[chess.Move],
) -> Tuple[Swing, Swing]:
    """(what the player's best line wins, what the opponent wins after the move played)."""
    user = board.turn
    played = walk(board, [your_move])
    after = played[0].after
    return (
        read_line(board, best_line, user),
        read_line(after, reply_line, not user, played[0]),
    )


def _name_loss(board: chess.Board, your_move: chess.Move, reply: Swing) -> Tuple[str, List[str]]:
    by_mechanism = {
        "fork": "allowed_fork",
        "pin": "allowed_pin_skewer",
        "skewer": "allowed_pin_skewer",
        "discoveredAttack": "allowed_discovered",
    }
    if reply.mechanism:
        return by_mechanism[reply.mechanism], [reply.mechanism]
    if is_bad_trade(board, your_move, reply):
        return "trade_counting_error", []
    return "hung_piece", ["hangingPiece"] if reply.event == 0 else []


def is_bad_trade(board: chess.Board, your_move: chess.Move, reply: Swing) -> bool:
    """The player started captures on one square and came out behind on that square."""
    if not board.is_capture(your_move) or reply.event is None:
        return False
    return all(step.captured_square == your_move.to_square for step in reply.steps[: reply.event + 1])


def mate_motifs(steps: List[Step], distance: int) -> List[str]:
    """Lichess theme names for a mating line, best theme first."""
    motifs = [f"mateIn{distance}"] if 1 <= distance <= 5 else []
    motifs.append("mate")
    if steps and steps[-1].after.is_checkmate():
        final = steps[-1].after
        king = final.king(final.turn)
        home = 0 if final.turn == chess.WHITE else 7
        mover = final.piece_type_at(steps[-1].move.to_square)
        if (
            chess.square_rank(king) == home
            and mover in (chess.ROOK, chess.QUEEN)
            and chess.square_rank(steps[-1].move.to_square) == home
            and _boxed_in_by_own_pieces(final, king)
        ):
            motifs.append("backRankMate")
    return motifs


def _boxed_in_by_own_pieces(board: chess.Board, king: chess.Square) -> bool:
    """At least one flight square off the back rank is blocked by the king's own side."""
    own = board.occupied_co[board.turn]
    return any(
        own & chess.BB_SQUARES[square] and chess.square_rank(square) != chess.square_rank(king)
        for square in board.attacks(king)
    )


def game_phase(board: chess.Board, move_number: int) -> str:
    pieces = sum(VALUES[p.piece_type] for p in board.piece_map().values() if p.piece_type != chess.PAWN)
    if pieces <= 13:
        return "endgame"
    return "opening" if move_number <= 10 else "middlegame"
