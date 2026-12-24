"""Read-only access to the practice history kept by Blunder Lab v1.

The old ``progress.db`` stored one schedule row per hash of position + best move, with no
position in it, so a row can only be found again by someone who already has the position.
``library.py`` therefore looks here whenever it creates a card. Nothing is ever written.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

import chess

from . import paths


def default_db_path() -> Path:
    override = os.environ.get("BLAB_PROGRESS_DB")
    return Path(override).expanduser() if override else paths.home() / "progress.db"


def puzzle_key(fen: str, best_uci: str) -> str:
    """How the old store identified a drill."""
    return hashlib.sha256(f"{fen}|{best_uci}".encode("utf-8")).hexdigest()[:24]


def _candidate_keys(fen: str, best_uci: str) -> List[str]:
    """The key for this best move first, then for every other legal move.

    The old key changed whenever the engine preferred another move, which happened to
    about one card in five between two analyses of the same game.
    """
    moves = [best_uci]
    try:
        moves += [m.uci() for m in chess.Board(fen).legal_moves if m.uci() != best_uci]
    except ValueError:
        pass
    return [puzzle_key(fen, uci) for uci in moves]


def old_history(
    username: str, fen: str, best_uci: str, db_path: Optional[Path] = None
) -> Optional[Dict[str, float]]:
    """The old schedule for this position, or None. Usernames match in any letter case."""
    db = Path(db_path) if db_path else default_db_path()
    if not db.is_file():
        return None
    keys = _candidate_keys(fen, best_uci)
    marks = ",".join("?" for _ in keys)
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT puzzle_key, ease, reps, interval_days, due, attempts, correct, last_ts "
            f"FROM srs WHERE lower(username) = lower(?) AND puzzle_key IN ({marks})",
            [username, *keys],
        ).fetchall()
    except sqlite3.Error:
        return None  # empty, damaged or foreign file: start the card afresh
    finally:
        con.close()
    if not rows:
        return None
    best = max(rows, key=lambda r: (r["puzzle_key"] == keys[0], r["last_ts"]))
    return {name: best[name] for name in best.keys() if name != "puzzle_key"}
