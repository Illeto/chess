"""What each kind of mistake is, why it happens and what to do about it.

Hand-written, for beginners: no centipawns, and nothing about a particular position
(that is ``notes.py``). ``habit`` is one short line to repeat before moving. Choosing
which positions to practise is ``training.py``'s job.
"""

from __future__ import annotations

from typing import Dict

from blab.models import CATEGORY_LABELS

CATEGORY_CONCEPTS: Dict[str, Dict[str, str]] = {
    "walked_into_mate": {
        "what": "Your move let your opponent force checkmate.",
        "why": "It is easy to look only at your own plan. Kings get caught when nearby pawns have moved, defenders have left, or there is no square to escape to.",
        "fix": "Look at every check your opponent could give after your move, and follow each one until your king is safe. If your king has no free square, make one before starting anything else.",
        "habit": "Before I move: what checks will my opponent have?",
    },
    "missed_mate": {
        "what": "You had a forced checkmate and played something else.",
        "why": "Checkmates hide among normal-looking moves, and taking a piece often feels like enough.",
        "fix": "When the enemy king has few squares left, go through all of your checks, even the ones that seem to give up a piece. For each one, count where the king can still go.",
        "habit": "King short of squares? Try every check first.",
    },
    "hung_piece": {
        "what": "Your opponent could win one of your pieces and get too little back.",
        "why": "Either the piece you moved landed on an attacked square, or you missed a threat to a piece somewhere else on the board.",
        "fix": "After your opponent moves, ask what that move attacks. Before you let go of your own piece, check that every piece you own is protected or out of reach.",
        "habit": "What is attacked right now, and is it protected?",
    },
    "allowed_fork": {
        "what": "Your opponent could attack two of your pieces with one move, and you could only save one.",
        "why": "Unprotected pieces and an exposed king are the usual targets. Knight jumps are the easiest to miss, because knights reach squares other pieces do not.",
        "fix": "Look at where each enemy knight, queen and pawn can go next, and ask what it would attack from there. Keep your pieces protecting each other.",
        "habit": "Can one enemy move hit two of my pieces?",
    },
    "allowed_pin_skewer": {
        "what": "Your opponent used a line through two of your pieces: the front one could not move without giving up the one behind it.",
        "why": "This happens when your king, queen or a rook stands on the same line as another of your pieces and an enemy bishop, rook or queen can reach that line.",
        "fix": "Notice when two of your valuable pieces share a row, column or diagonal. Move one of them away, or block the line, before an enemy piece gets there.",
        "habit": "Are two of my pieces lined up?",
    },
    "allowed_discovered": {
        "what": "Your opponent moved one piece and uncovered an attack from another piece behind it.",
        "why": "The danger is easy to overlook because the attacking piece itself never moves.",
        "fix": "Look along the lines of enemy bishops, rooks and queens, past the first piece in the way. If your king, queen or an unprotected piece is at the end, get it off that line.",
        "habit": "What happens if the piece in between moves?",
    },
    "trade_counting_error": {
        "what": "You started a series of captures and gave up more than you got.",
        "why": "The first capture looks good, but what counts is who is ahead when the captures on that square stop.",
        "fix": "Count the attackers and defenders of the square. Then play the captures through in your head, cheapest piece first, and add up what each side loses.",
        "habit": "If I take and they take back, who is ahead?",
    },
    "missed_free_capture": {
        "what": "Your opponent left a piece you could win, and you did not take it.",
        "why": "It is easy to keep following your own plan and not notice that the last move left something unprotected.",
        "fix": "After every enemy move, look at all of your captures. For each one, check whether they can take back. If not, or if you still come out ahead, take it.",
        "habit": "What can I capture, and can they take back?",
    },
    "missed_tactic": {
        "what": "You had a short series of moves that won something, and you missed it.",
        "why": "The first move often does not take anything itself. It gives a check, or creates a threat your opponent cannot fully answer.",
        "fix": "Look at your moves in this order: checks, captures, threats. For each one, find your opponent's best answer, then look for your next check or capture.",
        "habit": "Checks, captures, threats, then everything else.",
    },
    "dropped_pawn": {
        "what": "You lost a pawn, or left one of theirs that you could have won.",
        "why": "A pawn feels small, so its protection is easy to forget. In long games an extra pawn can become a queen.",
        "fix": "When you move a piece, check which pawns it was protecting. When an enemy pawn has no protection, see whether you can take it safely.",
        "habit": "Which pawns does this move leave alone?",
    },
    "positional_other": {
        "what": "Your position got worse, although nothing was clearly lost within a move or two.",
        "why": "These moves often use up time, leave a piece doing nothing, or make the king less safe. They are harder to see than a lost piece, so work on the other mistakes first.",
        "fix": "In the opening, bring out your knights and bishops and castle. Later, find your least useful piece and give it a better square.",
        "habit": "Which of my pieces is doing the least?",
    },
}


def concept(category: str) -> Dict[str, str]:
    """Label plus what/why/fix/habit. Unknown categories get the general advice."""
    known = category if category in CATEGORY_CONCEPTS else "positional_other"
    return {"category": known, "label": CATEGORY_LABELS[known], **CATEGORY_CONCEPTS[known]}
