"""Rank a player's weaknesses by what they cost: winning chances, not centipawns.

Only study-worthy mistakes count (ten points of winning chances or more, or a missed
short checkmate); small slips would otherwise drown the ones that decide games.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, Iterable, List, Mapping

from blab.models import CATEGORY_LABELS

STUDY_MIN_LOSS = 10.0
CATCH_ALL = "positional_other"
MAX_EXAMPLES = 3


def _get(row, key: str):
    return row.get(key) if isinstance(row, Mapping) else getattr(row, key, None)


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _words(value) -> List[str]:
    return [word.strip() for word in str(value or "").split(",") if word.strip()]


def is_study_worthy(row) -> bool:
    return _number(_get(row, "win_loss")) >= STUDY_MIN_LOSS or _get(row, "category") == "missed_mate"


def _game(row):
    """Whatever identifies the row's game: library id, address, or position in the run."""
    for key in ("game_id", "game_key", "url"):
        if _get(row, key):
            return key, _get(row, key)
    return "index", str(_get(row, "game_index"))


def _example(row) -> Dict[str, object]:
    keys = (
        "id", "game_id", "fen", "your_move_san", "best_move_san", "move_number",
        "user_color", "game_date", "url", "win_loss", "lost_piece", "lost_square",
    )
    return {key: _get(row, key) for key in keys if _get(row, key) not in (None, "")}


def build_error_profile(rows: Iterable, games: int = 0) -> List[dict]:
    """Categories ranked by winning chances lost, most costly first.

    Rows may be ``MoveFinding`` objects, CSV rows or library rows. "Quiet mistakes" are
    a leftover group with no single lesson, so they always come last. With ``games``
    given, each group also has ``per_game``: winning chances lost per game played.
    """
    groups: Dict[str, List[object]] = {}
    for row in rows:
        if is_study_worthy(row):
            groups.setdefault(_get(row, "category") or CATCH_ALL, []).append(row)
    total = sum(_number(_get(row, "win_loss")) for members in groups.values() for row in members)

    profile: List[dict] = []
    for category, members in groups.items():
        members.sort(key=lambda row: _number(_get(row, "win_loss")), reverse=True)
        lost = sum(_number(_get(row, "win_loss")) for row in members)
        group = {
            "category": category,
            "label": CATEGORY_LABELS.get(category, category),
            "count": len(members),
            "games_affected": len({_game(row) for row in members}),
            "win_loss": round(lost, 1),
            "share": lost / total if total else 0.0,
            "avg_win_loss": round(lost / len(members), 1),
            "phases": Counter(_get(row, "phase") for row in members if _get(row, "phase")).most_common(),
            "motifs": Counter(m for row in members for m in _words(_get(row, "motifs"))).most_common(),
            "examples": [_example(row) for row in members[:MAX_EXAMPLES]],
        }
        if games:
            group["per_game"] = round(lost / games, 1)
        profile.append(group)
    profile.sort(key=lambda g: (g["category"] == CATCH_ALL, -g["win_loss"], -g["count"]))
    return profile


def format_profile_lines(profile: List[dict]) -> List[str]:
    """Markdown lines for the report's weakness section."""
    if not profile:
        return []
    lines = ["## Where your games slip away", "", "Most costly first:", ""]
    for rank, group in enumerate(profile, start=1):
        times = "once" if group["count"] == 1 else f"{group['count']} times"
        games = "1 game" if group["games_affected"] == 1 else f"{group['games_affected']} games"
        phase = group["phases"][0][0] if group["phases"] else ""
        lines.append(
            f"{rank}. **{group['label']}**: {times} in {games}, "
            f"{group['share'] * 100:.0f}% of the winning chances you lost"
            + (f", mostly in the {phase}." if phase else ".")
        )
    lines.append("")
    return lines
