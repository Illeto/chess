"""Data shared by the whole app. No behaviour beyond simple derived values."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import chess
import chess.pgn

MATE_SCORE = 100_000
MATE_THRESHOLD = 90_000

# Bump when findings from older analyses should be recomputed.
ANALYSIS_VERSION = 2

CATEGORY_LABELS: Dict[str, str] = {
    "walked_into_mate": "Walked into checkmate",
    "missed_mate": "Missed a checkmate",
    "hung_piece": "Left a piece hanging",
    "allowed_fork": "Allowed a fork",
    "allowed_pin_skewer": "Allowed a pin or skewer",
    "allowed_discovered": "Allowed a discovered attack",
    "trade_counting_error": "Lost out in a trade",
    "missed_free_capture": "Missed a free piece",
    "missed_tactic": "Missed a winning tactic",
    "dropped_pawn": "Lost a pawn",
    "positional_other": "Quiet mistakes",
}
CATEGORIES: List[str] = list(CATEGORY_LABELS)


@dataclass
class AnalysisSettings:
    username: str
    engine_path: Path
    depth: Optional[int] = 10
    movetime_ms: Optional[int] = None
    verify_depth: int = 16
    threads: Optional[int] = None
    hash_mb: Optional[int] = None
    skip_opening_plies: int = 0
    # Severity cut-offs, in win-chance points (0-100 scale).
    inaccuracy: float = 5.0
    mistake: float = 10.0
    blunder: float = 15.0
    puzzle_min_loss: float = 10.0
    puzzle_min_eval_cp: int = -50
    max_pv_moves: int = 10  # half-moves kept of each line, enough to see an exchange end


@dataclass
class GameSource:
    """One fetched or loaded game. ``raw_game`` is Chess.com-shaped JSON when we have it."""

    game: chess.pgn.Game
    raw_game: Dict[str, object] = field(default_factory=dict)
    archive_url: str = ""
    site: str = "chesscom"  # "chesscom" | "lichess" | "pgn"


@dataclass
class MoveFinding:
    """One flagged move. Evaluations are always from the player's own side."""

    kind: str  # inaccuracy | mistake | blunder
    game_index: int
    game_date: str
    time_class: str
    url: str
    white: str
    black: str
    user_color: str  # "White" | "Black"
    ply: int  # 1-based half-move number of the player's move
    move_number: int
    fen: str  # position before the move
    your_move_san: str
    your_move_uci: str
    best_move_san: str
    best_move_uci: str
    eval_before_cp: int
    eval_after_cp: int
    eval_before: str  # "+1.20", "M+2", "M-1"
    eval_after: str
    win_before: float  # 0-100
    win_after: float
    win_loss: float
    pv_san: str  # best line from the position before the move
    pv_uci: str
    reply_san: str = ""  # what the opponent does after your move (their best line)
    reply_uci: str = ""
    category: str = "positional_other"
    motifs: str = ""  # comma separated Lichess theme names
    phase: str = ""  # opening | middlegame | endgame
    lost_piece: str = ""  # "knight" when a specific piece falls
    lost_square: str = ""  # its square after your move, e.g. "e4"
    material_lost: int = 0  # points lost in the reply line
    material_missed: int = 0  # points the best line would have won
    puzzle_type: str = ""  # "" | "win" | "safe"
    solution_uci: str = ""  # user, reply, user, ... ; starts with best_move_uci
    seconds_spent: Optional[float] = None
    clock_left: Optional[float] = None

    @property
    def study_worthy(self) -> bool:
        return self.win_loss >= 10 or self.category == "missed_mate"


@dataclass
class GameAnalysis:
    """Everything worth keeping about one analysed game."""

    source: GameSource
    game_key: str  # stable identity: the game's URL, else a hash of its moves and players
    url: str
    played_at: int  # epoch seconds, 0 if unknown
    game_date: str
    time_class: str
    user_color: str
    opponent: str
    result: str  # win | loss | draw | unknown
    termination: str
    user_rating: Optional[int]
    opponent_rating: Optional[int]
    eco: str
    opening: str
    moves_analyzed: int
    total_win_loss: float  # summed over all analysed moves, flagged or not
    findings: List[MoveFinding] = field(default_factory=list)
    # First position the player was clearly winning (>= +300 cp on two of their moves in a
    # row) in a game they did not win. None otherwise.
    let_slip_fen: Optional[str] = None
    let_slip_eval_cp: Optional[int] = None
    let_slip_ply: Optional[int] = None
    error: str = ""
