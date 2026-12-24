"""Daily practice: which positions to show, how answers are judged, and when they return.

Everything is decided on the server. A browser gets a position and its legal moves, never
the answer or a theme that gives it away, until the card is solved or the answer is shown.

A *step* is the player's move number within a card, from 0. A *showing* is one appearance of
a card, from ``position(step=0)`` until it is solved or revealed. Each showing records exactly
one attempt: a miss at the first hint, reveal or wrong move, else a clean solve at the end.
"""

from __future__ import annotations

import io
import json
import math
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

import chess
import chess.engine
import chess.pgn

from . import notes, puzzledb, scoring
from .errors import UserFacingError
from .library import MASTERED_SQL, Library, local_day
from .models import CATEGORY_LABELS, MATE_THRESHOLD

RELEARN_SECONDS = 600  # a missed card is due again this soon
MAX_MISSES_PER_DAY = 3  # after this many misses a card waits for another day
MAX_NEW_REPEATS = 2  # repeated opening mistakes per session, so tactics still get room
DEFAULT_LIMIT = chess.engine.Limit(depth=14)

# Lichess difficulty moves by these steps; they balance at 77% right, inside the 75-80% aim.
LEVEL_UP, LEVEL_DOWN = 18.0, 60.0
LEVEL_RANGE = (500.0, 2400.0)
DEFAULT_LEVEL = 900.0
LEVEL_MARGIN = 400  # a theme that runs out near the level is not topped up from far above it
# Used until a player has findings of their own.
STARTER_CATEGORIES = ("missed_free_capture", "missed_mate", "missed_tactic")
LICHESS_CATEGORIES = 3  # how many weaknesses share the Lichess part of a session
# Which of the current three biggest weaknesses gives the next new own position: 2:1:1.
OWN_MIX = (0, 1, 0, 2)

# Repeated opening moves cost at least 10 points. Several other moves are usually fine that
# early, so a card for one accepts more than other cards do, except the repeated move itself.
REPEAT_TOLERANCE = 7.5

PLAYOUT_MOVES = 10
PLAYOUT_WIN_CP = 800
PLAYOUT_BIG_DROP = 15.0  # win-chance points
PLAYOUT_LIMIT = chess.engine.Limit(depth=12)


# ---------- today's queue ----------


def today(
    lib: Library,
    player_id: int,
    size: int = 10,
    category: Optional[str] = None,
    extra: bool = False,
    now: Optional[float] = None,
) -> List[dict]:
    """The positions still to do today, in order; at most ``size``.

    The list is chosen once per local day (per ``category`` drill) and stored, so a reload
    continues where the player was. Solved cards drop out and missed ones go to the end.
    ``extra`` adds another ``size`` positions for someone who wants to go on.
    """
    now = time.time() if now is None else now
    size = max(1, min(50, int(size)))
    entries, target = _load_queue(lib, player_id, category, now)
    if extra or target < size or len(entries) < target:
        target = target + size if extra else max(target, size)
        entries = _fill_queue(lib, player_id, category, entries, target, now)
        _save_queue(lib, player_id, category, entries, target, now)
    remaining, _done = _split_queue(lib, player_id, entries, now)
    return remaining[:size]


def today_summary(
    lib: Library, player_id: int, category: Optional[str] = None, now: Optional[float] = None
) -> dict:
    """Progress through today's list, for 'n of m'. All zero before ``today`` was called."""
    now = time.time() if now is None else now
    entries, _target = _load_queue(lib, player_id, category, now)
    remaining, done = _split_queue(lib, player_id, entries, now)
    return {"total": len(remaining) + done, "done": done, "remaining": len(remaining)}


def _fingerprint(lib: Library, player_id: int) -> str:
    """Changes when an analysis adds or drops own positions."""
    with lib.read() as con:
        row = con.execute(
            "SELECT COUNT(*), MAX(id) FROM cards "
            "WHERE player_id = ? AND active = 1 AND source != 'lichess'",
            (player_id,),
        ).fetchone()
    return f"{row[0]}:{row[1]}"


def _load_queue(
    lib: Library, player_id: int, category: Optional[str], now: float
) -> Tuple[List[list], int]:
    """Today's stored entries as [card id, time added], and how many were asked for.

    A list nobody has started is dropped when new games came in: otherwise opening the page
    during the first analysis would fix a day's practice on whatever was there by then.
    """
    with lib.read() as con:
        row = con.execute(
            "SELECT * FROM queues WHERE player_id = ? AND day = ? AND scope = ?",
            (player_id, local_day(now), category or ""),
        ).fetchone()
        if row is None:
            return [], 0
        entries = json.loads(row["entries"])
        if row["fingerprint"] != _fingerprint(lib, player_id):
            started = any(
                con.execute(
                    "SELECT 1 FROM cards WHERE id = ? AND "
                    "(last_ts >= ? OR (showing_state != '' AND showing_step > 0))",
                    (card_id, added),
                ).fetchone()
                for card_id, added in entries
            )
            if not started:
                return [], 0
    return entries, row["target"]


def _save_queue(
    lib: Library,
    player_id: int,
    category: Optional[str],
    entries: List[list],
    target: int,
    now: float,
) -> None:
    fingerprint = _fingerprint(lib, player_id)
    with lib.write() as con:
        con.execute(
            "DELETE FROM queues WHERE player_id = ? AND day != ?", (player_id, local_day(now))
        )
        con.execute(
            "INSERT OR REPLACE INTO queues (player_id, day, scope, target, fingerprint, entries) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (player_id, local_day(now), category or "", target, fingerprint, json.dumps(entries)),
        )


def _split_queue(
    lib: Library, player_id: int, entries: List[list], now: float
) -> Tuple[List[dict], int]:
    """(cards still to do, number finished) from the attempts made since each was added."""
    fresh: List[dict] = []
    missed: List[Tuple[float, dict]] = []
    done = 0
    with lib.read() as con:
        for card_id, added in entries:
            card = con.execute(
                "SELECT * FROM cards WHERE id = ? AND player_id = ? AND active = 1",
                (card_id, player_id),
            ).fetchone()
            if card is None:
                continue
            tries = con.execute(
                "SELECT ts, correct FROM attempts WHERE card_id = ? AND ts >= ? ORDER BY ts, id",
                (card_id, added),
            ).fetchall()
            misses = sum(not t["correct"] for t in tries)
            if not tries:
                state = "new" if card["due"] is None else "due"
                fresh.append(_public_card(dict(card), state))
            elif tries[-1]["correct"] or misses >= MAX_MISSES_PER_DAY:
                done += 1
            else:
                missed.append((tries[-1]["ts"], _public_card(dict(card), "again")))
    missed.sort(key=lambda item: item[0])
    return fresh + [card for _ts, card in missed], done


def _public_card(card: dict, state: str) -> dict:
    """What a list may show about a card before it is solved: no category, no answer."""
    return {
        "id": card["id"],
        "source": card["source"],
        "state": state,
        "side": card["side"],
        "moves_asked": _moves_asked(card),
    }


def _fill_queue(
    lib: Library,
    player_id: int,
    category: Optional[str],
    entries: List[list],
    target: int,
    now: float,
) -> List[list]:
    """Add cards up to ``target``: due, then new own positions, then Lichess puzzles."""
    finished = _finished_ids(lib, player_id, entries, now)
    tired = _missed_enough(lib, player_id, now)
    chosen = [int(e[0]) for e in entries]
    entries = list(entries)

    def add(ids: Sequence[int], most: Optional[int] = None) -> None:
        for card_id in [i for i in ids if i not in tired][:most]:
            if len(entries) >= target:
                return
            if card_id in chosen:
                if card_id not in finished:
                    continue
                # Missed and then solved earlier today, and due again: a fresh entry.
                entries[:] = [e for e in entries if e[0] != card_id]
                finished.discard(card_id)
            else:
                chosen.append(card_id)
            entries.append([card_id, now])

    where, params = "player_id = ? AND active = 1", [player_id]
    if category:
        where += " AND category = ?"
        params.append(category)
    with lib.read() as con:

        def ids(condition: str, order: str, *more: object) -> List[int]:
            rows = con.execute(
                f"SELECT id FROM cards WHERE {where} AND {condition} ORDER BY {order}",
                [*params, *more],
            )
            return [r[0] for r in rows]

        due = ids("due <= ?", "due, id", now)
        # By the size of the leak, so the costliest habit is practised first.
        repeats = ids(
            "due IS NULL AND repeat_id IS NOT NULL",
            "(SELECT rank FROM repeats r WHERE r.id = repeat_id)",
        )
        newest = (
            "SELECT {} FROM findings f JOIN games g ON g.id = f.game_id WHERE f.id = finding_id"
        )
        own = con.execute(
            f"SELECT id, category FROM cards WHERE {where} AND due IS NULL AND source != 'lichess' "
            f"ORDER BY ({newest.format('g.sort_at')}) DESC, ({newest.format('f.win_loss')}) DESC, id",
            params,
        ).fetchall()
        waiting = ids("due IS NULL AND source = 'lichess'", "id")

    rank = {name: i for i, name in enumerate(lib.weaknesses(player_id))}
    groups: Dict[str, List[int]] = {}
    for row in sorted(own, key=lambda r: rank.get(r["category"], len(rank))):
        groups.setdefault(row["category"], []).append(row["id"])
    quiet = groups.pop("positional_other", [])
    own_ids = _mix(list(groups.values())) + quiet
    add(due)
    add(repeats, MAX_NEW_REPEATS)
    add([card_id for card_id in own_ids if card_id not in repeats])
    add(waiting)  # chosen on an earlier day and never reached
    missing = target - len(entries)
    if missing > 0:
        add(_new_lichess_cards(lib, player_id, category, missing, now))
    return entries


def _mix(groups: List[List[int]]) -> List[int]:
    """Take turns between the first three groups; the next one moves up when one runs out.

    Ten positions of one kind in a row would tell the player what to look for.
    """
    current: List[List[int]] = []
    order: List[int] = []
    while True:
        current = [group for group in current if group]
        while len(current) < 1 + max(OWN_MIX) and groups:
            current.append(list(groups.pop(0)))
        if not current:
            return order
        for turn in OWN_MIX:
            if turn < len(current) and current[turn]:
                order.append(current[turn].pop(0))


def _missed_enough(lib: Library, player_id: int, now: float) -> set:
    """Cards missed so often today that they wait for another day."""
    with lib.read() as con:
        rows = con.execute(
            "SELECT card_id FROM attempts WHERE player_id = ? AND day = ? AND correct = 0 "
            "GROUP BY card_id HAVING COUNT(*) >= ?",
            (player_id, local_day(now), MAX_MISSES_PER_DAY),
        ).fetchall()
    return {row[0] for row in rows}


def _finished_ids(lib: Library, player_id: int, entries: List[list], now: float) -> set:
    remaining, _done = _split_queue(lib, player_id, entries, now)
    open_ids = {card["id"] for card in remaining}
    return {int(e[0]) for e in entries} - open_ids


# ---------- Lichess puzzles near the player's level ----------


def lichess_level(lib: Library, player_id: int) -> float:
    """Puzzle rating to aim for: starts at the player's own rating, then follows results."""
    with lib.read() as con:
        row = con.execute(
            "SELECT puzzle_rating, (SELECT user_rating FROM games g WHERE g.player_id = p.id "
            "AND user_rating IS NOT NULL ORDER BY sort_at DESC, id DESC LIMIT 1) AS rating "
            "FROM players p WHERE id = ?",
            (player_id,),
        ).fetchone()
    if row is None:
        return DEFAULT_LEVEL
    return _clamp_level(float(row["puzzle_rating"] or row["rating"] or DEFAULT_LEVEL))


def _clamp_level(level: float) -> float:
    return max(LEVEL_RANGE[0], min(LEVEL_RANGE[1], level))


def _new_lichess_cards(
    lib: Library, player_id: int, category: Optional[str], count: int, now: float
) -> List[int]:
    """Create cards for the player's main weaknesses, the biggest getting the most."""
    themes = puzzledb.CATEGORY_THEMES
    if category:
        wanted = [category] if themes.get(category) else []
    else:
        wanted = [c for c in lib.weaknesses(player_id) if themes.get(c)][:LICHESS_CATEGORIES]
        wanted = wanted or [c for c in STARTER_CATEGORIES if themes.get(c)]
    if not wanted:
        return []
    with lib.read() as con:
        seen = {
            r[0]
            for r in con.execute(
                "SELECT puzzle_id FROM cards WHERE player_id = ? AND puzzle_id IS NOT NULL",
                (player_id,),
            )
        }
    level = int(round(lichess_level(lib, player_id)))
    created: List[int] = []
    # Half of what is missing goes to the biggest weakness, half of the rest to the next.
    # The second pass fills up from whichever theme still has puzzles.
    for share in (2, 1):
        for name in wanted:
            need = math.ceil((count - len(created)) / share)
            if need <= 0:
                return created
            seed = f"{player_id}:{local_day(now)}:{name}:{len(seen)}"
            puzzles = puzzledb.query(
                themes[name], need, rating=level, exclude=frozenset(seen), seed=seed
            )
            for puzzle in puzzles:
                seen.add(str(puzzle["puzzle_id"]))
                if int(puzzle["rating"]) > level + LEVEL_MARGIN:
                    continue  # a short session beats a hopeless puzzle
                card_id = lib.add_lichess_card(player_id, puzzle, name)
                if card_id is not None:
                    created.append(card_id)
    return created[:count]


# ---------- schedule ----------


def _days_later(now: float, days: float) -> float:
    """Local midnight ``days`` days on, so an evening's practice is due again next morning."""
    day = datetime.fromtimestamp(now).date() + timedelta(days=max(1, round(days)))
    return datetime(day.year, day.month, day.day).timestamp()


def schedule(card: dict, clean: bool, now: float) -> Tuple[dict, bool]:
    """(changed schedule fields, whether the card moved forward): one SM-2 step.

    A miss always brings the card back in ten minutes. A clean solve only counts when the
    card is new or due, so answering the same card over and over proves nothing.
    """
    ease = card["ease"]
    if not clean:
        return {
            "ease": max(1.3, round(ease - 0.32, 3)),
            "reps": 0,
            "interval_days": 0.0,
            "due": now + RELEARN_SECONDS,
            "correct_days": 0,
        }, False
    if card["due"] is not None and card["due"] > now:
        return {}, False
    ease = round(ease + 0.1, 3)
    reps = card["reps"] + 1
    interval = {1: 1.0, 2: 6.0}.get(reps) or round(max(6.0, card["interval_days"]) * ease, 2)
    changes = {"ease": ease, "reps": reps, "interval_days": interval}
    changes["due"] = _days_later(now, interval)
    if card["last_correct_day"] != local_day(now):
        changes["correct_days"] = card["correct_days"] + 1
        changes["last_correct_day"] = local_day(now)
    return changes, True


def _record(con, card: dict, clean: bool, reason: str, move_uci: str, now: float) -> None:
    """Write the one attempt of this showing. ``card`` was read in the same transaction."""
    changes, advanced = schedule(card, clean, now)
    changes.update(
        attempts=card["attempts"] + 1, correct=card["correct"] + int(clean), last_ts=now
    )
    _set(con, "cards", card["id"], changes)
    con.execute(
        "INSERT INTO attempts (card_id, player_id, ts, day, correct, reason, move_uci, advanced, "
        "category, source, rating) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            card["id"],
            card["player_id"],
            now,
            local_day(now),
            int(clean),
            reason,
            move_uci,
            int(advanced),
            card["category"],
            card["source"],
            card["rating"],
        ),
    )


def _set(con, table: str, row_id: int, values: dict) -> None:
    names = ", ".join(f"{name} = ?" for name in values)
    con.execute(f"UPDATE {table} SET {names} WHERE id = ?", [*values.values(), row_id])


def _load(con, card_id: int) -> dict:
    row = con.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
    if row is None:
        raise UserFacingError("That position is no longer in your library.")
    return dict(row)


def _open_showing(con, card: dict) -> None:
    card.update(showing=card["showing"] + 1, showing_state="open", showing_step=0)
    _set(
        con,
        "cards",
        card["id"],
        {"showing": card["showing"], "showing_state": "open", "showing_step": 0},
    )


def _miss(con, card: dict, reason: str, move_uci: str, now: float) -> bool:
    """Count this showing as not clean, unless it is already decided."""
    if card["showing_state"] == "":
        _open_showing(con, card)
    if card["showing_state"] != "open":
        return False
    first_time = card["attempts"] == 0
    _record(con, card, False, reason, move_uci, now)
    _set(con, "cards", card["id"], {"showing_state": "missed"})
    card["showing_state"] = "missed"
    if first_time:
        _move_level(con, card, -LEVEL_DOWN)
    return True


def _solve(con, card: dict, move_uci: str, now: float) -> bool:
    """Finish the showing; returns whether that recorded a clean attempt."""
    clean = card["showing_state"] == "open"
    if clean:
        first_time = card["attempts"] == 0
        _record(con, card, True, "solved", move_uci, now)
        if first_time:
            _move_level(con, card, LEVEL_UP)
    _set(con, "cards", card["id"], {"showing_state": "done"})
    return clean


def _move_level(con, card: dict, change: float) -> None:
    """Follow first tries at Lichess puzzles; repeats would make the player look stronger."""
    if card["source"] != "lichess":
        return
    row = con.execute(
        "SELECT puzzle_rating, (SELECT COUNT(*) FROM attempts a WHERE a.player_id = p.id "
        "AND a.source = 'lichess') AS tries FROM players p WHERE id = ?",
        (card["player_id"],),
    ).fetchone()
    # Bigger steps at first: game ratings and puzzle ratings are on different scales.
    if row["tries"] <= 15:
        change *= 2
    level = float(row["puzzle_rating"] or card["rating"] or DEFAULT_LEVEL)
    _set(con, "players", card["player_id"], {"puzzle_rating": _clamp_level(level + change)})


# ---------- one card ----------


def _solution(card: dict) -> List[str]:
    return card["solution_uci"].split()


def _moves_asked(card: dict) -> int:
    return (len(_solution(card)) + 1) // 2


def _board_at(card: dict, step: int) -> chess.Board:
    """The board at the player's move ``step``, after replaying the stored line."""
    board = chess.Board(card["fen"])
    for uci in _solution(card)[: 2 * step]:
        board.push_uci(uci)
    return board


def _check_step(card: dict, step: object) -> int:
    """Only steps the player has reached: a later position would show the earlier answer."""
    reached = card["showing_step"] if card["showing_state"] else 0
    if isinstance(step, bool) or not isinstance(step, int) or not 0 <= step <= reached:
        raise UserFacingError("That step is not open yet. Reload the position and try again.")
    return step


def parse_move(board: chess.Board, text: object) -> chess.Move:
    """Read 'e2e4', 'e7e8q' or 'Nf3'. Raises for anything that is not legal here."""
    text = str(text or "").strip()
    try:
        move = chess.Move.from_uci(text.lower())
        if move in board.legal_moves:
            return move
    except ValueError:
        pass
    try:
        move = board.parse_san(text)
        if move:  # python-chess reads "0000" and "--" as passing the turn
            return move
    except ValueError:
        pass
    raise UserFacingError(f"'{text[:20]}' is not a legal move here.")


def _side(board: chess.Board) -> str:
    return "white" if board.turn == chess.WHITE else "black"


def _legal(board: chess.Board) -> List[str]:
    return sorted(m.uci() for m in board.legal_moves)


def position(
    lib: Library,
    card_id: int,
    step: int = 0,
    again: bool = False,
    now: Optional[float] = None,
) -> dict:
    """What the player may see before answering.

    Asking for step 0 starts a new showing once the last one is over. A reload in the middle
    of a showing continues it, so a hint or a wrong try is not forgotten. ``again`` starts a
    new one for a card that was left after a miss and now comes back in the queue, but a
    reload of that second look continues it too.
    """
    now = time.time() if now is None else now
    with lib.write() as con:
        card = _load(con, card_id)
        if step == 0:
            state = card["showing_state"]
            due_again = state == "missed" and card["due"] is not None and card["due"] <= now
            back = again and state == "missed" and _came_back(con, card, now)
            if state in ("", "done") or due_again or back:
                _open_showing(con, card)
        step = _check_step(card, step)
    board = _board_at(card, step)
    return {
        "id": card["id"],
        "fen": board.fen(),
        "side": _side(board),
        "legal": _legal(board),
        "step": step,
        "moves_asked": _moves_asked(card),
        "check": board.is_check(),
        "context": _context(lib, card),
    }


def _came_back(con, card: dict, now: float) -> bool:
    """Was the card left after its latest miss, rather than reloaded? Yes if it was the first
    miss today, as that showing was opened without ``again``, or if another card came after it.
    """
    today, others = con.execute(
        "SELECT COALESCE(SUM(card_id = :card AND day = :day), 0), "
        "COALESCE(SUM(id > (SELECT MAX(id) FROM attempts WHERE card_id = :card)), 0) "
        "FROM attempts WHERE player_id = :player",
        {"card": card["id"], "day": local_day(now), "player": card["player_id"]},
    ).fetchone()
    return today == 1 or others > 0


def _context(lib: Library, card: dict) -> dict:
    """Where the position comes from. No link: it would lead to the played or best move."""
    context = {"source": card["source"], "seen_before": card["attempts"] > 0}
    if card["source"] == "lichess":
        context["rating"] = card["rating"]
        return context
    context["move_number"] = chess.Board(card["fen"]).fullmove_number
    if card["finding_id"]:
        finding = lib.finding(card["finding_id"])
        if finding:
            context.update(
                date=finding["game_date"],
                opponent=finding["opponent"],
                time_class=finding["time_class"],
                move_number=finding["move_number"],
            )
            context["last_move"] = _move_before(lib, finding)
    repeat = lib.repeat(card["repeat_id"]) if card["repeat_id"] else None
    if repeat:
        context["times_reached"] = repeat["times_reached"]
        game = chess.pgn.read_game(io.StringIO(repeat.get("moves_san") or ""))
        context.setdefault("last_move", game.end().move.uci() if game and game.end().move else "")
    return context


def _move_before(lib: Library, finding: dict) -> str:
    """The opponent's move that led to the position, so the board can mark it; "" if none."""
    row = lib.game(finding["game_id"])
    game = chess.pgn.read_game(io.StringIO(row["pgn"])) if row else None
    if game is None:
        return ""
    for node in game.mainline():
        if node.ply() == finding["ply"] - 1:
            return node.move.uci() if node.board().fen() == finding["fen"] else ""
    return ""


def hint(lib: Library, card_id: int, step: int = 0, now: Optional[float] = None) -> dict:
    """Which piece to move, and the theme. Marks the showing as not clean."""
    now = time.time() if now is None else now
    with lib.write() as con:
        card = _load(con, card_id)
        step = _check_step(card, step)
        recorded = _miss(con, card, "hint", "", now)
    board = _board_at(card, step)
    square = chess.Move.from_uci(_solution(card)[2 * step]).from_square
    piece = chess.piece_name(board.piece_type_at(square) or chess.PAWN)
    text = f"Look at your {piece} on {chess.square_name(square)}."
    theme = ""
    if card["source"] == "lichess":
        skill = puzzledb.skill(card["themes"])
        text += f" {skill.hint}" if skill.hint else ""
    elif card["category"] != "positional_other":
        theme = CATEGORY_LABELS.get(card["category"], "")
    return {
        "square": chess.square_name(square),
        "piece": piece,
        "text": text,
        "theme": theme,
        "recorded": recorded,
    }


def reveal(lib: Library, card_id: int, now: Optional[float] = None) -> dict:
    """Show the answer. Counts as a miss unless the showing was already decided."""
    now = time.time() if now is None else now
    with lib.write() as con:
        card = _load(con, card_id)
        step = card["showing_step"] if card["showing_state"] else 0
        recorded = _miss(con, card, "reveal", "", now)
        _set(con, "cards", card_id, {"showing_state": "done"})
    return {"done": True, "correct": False, "recorded": recorded, **_answer_sheet(lib, card, step)}


def answer(
    lib: Library,
    card_id: int,
    move: str,
    step: int = 0,
    hinted: bool = False,
    first_try: bool = True,
    engine: Optional[chess.engine.SimpleEngine] = None,
    limit: Optional[chess.engine.Limit] = None,
    now: Optional[float] = None,
) -> dict:
    """Judge one move. ``hinted`` and ``first_try`` can only make a result worse.

    ``recorded`` says whether this very call wrote the showing's attempt; ``clean`` whether
    the solved showing counted as right.
    """
    now = time.time() if now is None else now
    card = lib.card(card_id)
    if card is None:
        raise UserFacingError("That position is no longer in your library.")
    step = _check_step(card, step)
    board = _board_at(card, step)
    played = parse_move(board, move)
    solution = _solution(card)
    stored = solution[2 * step]
    repeat = lib.repeat(card["repeat_id"]) if card["source"] == "repeat" else None
    grade = _grade(card, repeat, board, played, stored, engine, limit or DEFAULT_LIMIT)
    last_step = step + 1 >= _moves_asked(card)
    done = grade.correct and (last_step or played.uci() != stored)

    # The engine search above runs outside the transaction, so the card is read again here:
    # two quick clicks must still record one attempt.
    recorded = clean = False
    with lib.write() as con:
        fresh = _load(con, card_id)
        if fresh["showing"] != card["showing"] or fresh["solution_uci"] != card["solution_uci"]:
            raise UserFacingError("This position was restarted elsewhere. Reload it.")
        if fresh["showing_state"] == "":
            _open_showing(con, fresh)
        if not grade.correct:
            recorded = _miss(con, fresh, "wrong", played.uci(), now)
        elif hinted or not first_try:
            recorded = _miss(con, fresh, "hint" if hinted else "wrong", played.uci(), now)
        if done and fresh["showing_state"] != "done":
            clean = _solve(con, fresh, played.uci(), now)
            recorded = recorded or clean
        elif grade.correct and not done and fresh["showing_step"] <= step:
            _set(con, "cards", card_id, {"showing_step": step + 1})

    your_san = board.san(played)
    result = {
        "correct": grade.correct,
        "done": done,
        "verdict": grade.verdict,
        "your_san": your_san,
        "your_uci": played.uci(),
        "reply": None,
        "next_step": None,
        "fen": board.fen(),
        "legal": _legal(board),
        "refutation": None,
        "recorded": recorded,
    }
    if not grade.correct:
        after = board.copy(stack=False)
        after.push(played)
        result["your_fen"] = after.fen()
        if grade.refutation_uci:
            after.push_uci(grade.refutation_uci)
            result["refutation"] = {
                "san": grade.refutation_san,
                "uci": grade.refutation_uci,
                "fen": after.fen(),
            }
        return result

    board.push(played)
    result["your_fen"] = board.fen()
    if done:
        result.update(fen=board.fen(), legal=[], clean=clean, **_answer_sheet(lib, card, step))
        return result
    reply = chess.Move.from_uci(solution[2 * step + 1])
    reply_san = board.san(reply)
    board.push(reply)
    result.update(
        reply={"uci": reply.uci(), "san": reply_san, "fen": board.fen()},
        next_step=step + 1,
        fen=board.fen(),
        legal=_legal(board),
        side=_side(board),
    )
    return result


def _grade(
    card: dict,
    repeat: Optional[dict],
    board: chess.Board,
    move: chess.Move,
    stored: str,
    engine: Optional[chess.engine.SimpleEngine],
    limit: chess.engine.Limit,
) -> scoring.Grade:
    """Own positions accept anything as good as the stored move. Lichess puzzles have one
    right answer by construction, except that every immediate checkmate is right."""
    if repeat and move.uci() != repeat["move_uci"]:
        return scoring.grade_move(board, move, stored, engine, limit, REPEAT_TOLERANCE)
    if card["source"] != "lichess" or move.uci() == stored:
        return scoring.grade_move(board, move, stored, engine, limit)
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return scoring.Grade(True, "Checkmate!")
    grade = scoring.grade_move(board, move, stored, engine, limit)
    if grade.correct:
        return scoring.Grade(False, "Not bad, but there is something stronger here.")
    return grade


def _answer_sheet(lib: Library, card: dict, step: int) -> dict:
    """Everything that was held back: best move, full line, explanation, link."""
    board = _board_at(card, step)
    best_san = board.san(chess.Move.from_uci(_solution(card)[2 * step]))
    finding = lib.finding(card["finding_id"]) if card["finding_id"] else None
    repeat = lib.repeat(card["repeat_id"]) if card["repeat_id"] else None
    line = card["solution_uci"]
    for longer in ((finding or {}).get("pv_uci"), (repeat or {}).get("line_uci")):
        if longer and longer.split()[: len(line.split())] == line.split():
            line = longer
    category, label = card["category"], CATEGORY_LABELS.get(card["category"], card["category"])
    if card["source"] == "lichess":  # what it trains is not always what it asks for
        category, label, _hint = puzzledb.skill(card["themes"])
    sheet = {
        "best_san": best_san,
        "best_uci": _solution(card)[2 * step],
        "start_fen": card["fen"],
        "line": line_steps(card["fen"], line),
        "note": _note(card, finding, repeat),
        "habit": _habit(category),
        "url": card["url"],
        "category": category,
        "category_label": label,
    }
    if card["source"] == "own" and finding:
        sheet["played_san"] = finding["your_move_san"]
        sheet["finding_id"] = finding["id"]
    elif repeat:
        sheet["played_san"] = repeat["move_san"]
    return sheet


def line_steps(fen: str, line_uci: str) -> List[dict]:
    """A line as moves to step through, each with the board after it. Stops at nonsense."""
    board = chess.Board(fen)
    steps = []
    for uci in line_uci.split():
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            break
        if move not in board.legal_moves:
            break
        san = board.san(move)
        board.push(move)
        steps.append({"san": san, "uci": uci, "fen": board.fen()})
    return steps


def _note(card: dict, finding: Optional[dict], repeat: Optional[dict]) -> str:
    parts = []
    explained = notes.note(finding) if finding and card["source"] == "own" else ""
    if repeat:
        before, after = (
            notes.standing(repeat.get(key, 0)) for key in ("eval_before_cp", "eval_after_cp")
        )
        parts.append(
            f"You reached this position in {repeat['times_reached']} recent games and played "
            f"{repeat['move_san']} in {repeat['count']} of them."
        )
        if before != after:
            parts.append(f"That move takes you from {before} to {after}.")
        if repeat["best_san"] not in explained:
            parts.append(f"{repeat['best_san']} is better.")
    parts.append(explained)
    return " ".join(p for p in parts if p)


def _habit(category: str) -> str:
    from . import lessons

    return lessons.CATEGORY_CONCEPTS.get(category, {}).get("habit", "")


def category_progress(
    lib: Library, player_id: int, now: Optional[float] = None
) -> Dict[str, dict]:
    """Per category: own positions plus practised Lichess ones, and how far they have come."""
    now = time.time() if now is None else now
    with lib.read() as con:
        rows = con.execute(
            f"""
            SELECT category, COUNT(*) AS total, SUM(due IS NOT NULL) AS seen,
                SUM({MASTERED_SQL}) AS mastered, SUM(COALESCE(due <= ?, 0)) AS due,
                SUM(attempts) AS attempts, SUM(correct) AS correct
            FROM cards WHERE player_id = ? AND active = 1
                AND (source != 'lichess' OR due IS NOT NULL)
            GROUP BY category
            """,
            (now, player_id),
        ).fetchall()
    return {r["category"]: {k: r[k] for k in r.keys() if k != "category"} for r in rows}


# ---------- playing out a winning position ----------


def list_playouts(lib: Library, player_id: int) -> List[dict]:
    """Winning positions the player let slip, newest game first."""
    return [
        {k: row[k] for k in row if k not in ("moves", "took_back", "player_id")}
        for row in lib.playouts(player_id)
    ]


def get_playout(lib: Library, playout_id: int) -> dict:
    """A playout with the current board, so a reload can continue it."""
    row = lib.playout(playout_id)
    if row is None:
        raise UserFacingError("That position is no longer in your library.")
    history = row["moves"].split()
    return {
        **{k: row[k] for k in row if k not in ("moves", "took_back", "player_id", "fen")},
        "start_fen": row["fen"],
        **_playout_state(row["fen"], history, row["status"], row["took_back"]),
    }


def _playout_state(fen: str, history: List[str], status: str, took_back: int) -> dict:
    board = _replay(fen, history)
    playing = status in ("new", "playing")
    return {
        "fen": board.fen(),
        "side": _side(chess.Board(fen)),
        "legal": _legal(board) if playing else [],
        "history": history,
        "status": status,
        "finished": not playing,
        "moves_played": (len(history) + 1) // 2,
        "can_take_back": bool(history) and not took_back and status not in ("won", "given_up"),
    }


def _replay(fen: str, history: Sequence[str]) -> chess.Board:
    board = chess.Board(fen)
    for uci in history:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise UserFacingError("Those moves do not fit this position. Start it again.")
        board.push(move)
    return board


def start_playout(lib: Library, playout_id: int, now: Optional[float] = None) -> dict:
    """Begin a new try from the position in the game."""
    now = time.time() if now is None else now
    with lib.write() as con:
        con.execute(
            "UPDATE playouts SET status = 'playing', moves = '', took_back = 0, "
            "tries = tries + 1, last_ts = ? WHERE id = ?",
            (now, playout_id),
        )
    return get_playout(lib, playout_id)


def give_up_playout(lib: Library, playout_id: int, now: Optional[float] = None) -> dict:
    """End the current try without a result on the board."""
    now = time.time() if now is None else now
    with lib.write() as con:
        con.execute(
            "UPDATE playouts SET status = 'given_up', last_ts = ? "
            "WHERE id = ? AND status = 'playing'",
            (now, playout_id),
        )
    return get_playout(lib, playout_id)


def playout_move(
    lib: Library,
    playout_id: int,
    move: str,
    history: Sequence[str],
    engine: chess.engine.SimpleEngine,
    limit: Optional[chess.engine.Limit] = None,
    now: Optional[float] = None,
) -> dict:
    """Play the player's move and the engine's reply.

    ``history`` is every move (UCI) since the start position and must match the server's own
    record. Sending it without the last move pair takes that pair back, once per try. The
    caller passes an engine already set to a beatable strength. A try is won by winning the
    game, or by still being +8 or mating after ten moves.
    """
    now = time.time() if now is None else now
    limit = limit or PLAYOUT_LIMIT
    row = lib.playout(playout_id)
    if row is None:
        raise UserFacingError("That position is no longer in your library.")
    stored = row["moves"].split()
    history = [str(uci) for uci in history or []]
    status, took_back = row["status"], row["took_back"]
    if status == "new" and not history:
        start_playout(lib, playout_id, now)
        status = "playing"
    if status == "playing" and history == stored:
        pass
    elif (
        stored
        and not took_back
        and status in ("playing", "drawn", "lost")
        and history == stored[: (len(stored) - 1) // 2 * 2]
    ):
        took_back = 1
    elif status not in ("new", "playing"):
        raise UserFacingError("This try is finished. Start it again to play on.")
    else:
        raise UserFacingError("Those moves do not match this try. Reload the position.")

    board = _replay(row["fen"], history)
    color = board.turn
    played = parse_move(board, move)
    before = scoring.score_for_color(engine.analyse(board, limit, game=object()), color)[0]
    your_san = board.san(played)
    board.push(played)
    status = _game_status(board, color)
    if status == "playing":
        after = scoring.score_for_color(engine.analyse(board, limit, game=object()), color)[0]
    else:
        after = {"won": scoring.MATE_SCORE, "lost": -scoring.MATE_SCORE}.get(status, 0)
    drop = scoring.win_loss(before, after)

    held = len(history) // 2 + 1 >= PLAYOUT_MOVES and after >= PLAYOUT_WIN_CP
    reply = None
    if status == "playing" and held:
        status = "won"
    elif status == "playing":
        answer_move = engine.play(board, limit, game=playout_id).move
        if answer_move is None:  # the engine resigned
            status = "won"
        else:
            reply = {"uci": answer_move.uci(), "san": board.san(answer_move)}
            board.push(answer_move)
            reply["fen"] = board.fen()
            status = _game_status(board, color)

    moves = [m.uci() for m in board.move_stack]
    with lib.write() as con:
        # Two quick clicks, or a second window: only the first may continue this try.
        changed = con.execute(
            "UPDATE playouts SET status = ?, moves = ?, took_back = ?, wins = wins + ?, "
            "last_ts = ? WHERE id = ? AND moves = ? AND took_back = ? AND status != 'given_up'",
            (
                status,
                " ".join(moves),
                took_back,
                int(status == "won"),
                now,
                playout_id,
                row["moves"],
                row["took_back"],
            ),
        ).rowcount
    if not changed:
        raise UserFacingError("Those moves do not match this try. Reload the position.")
    big_drop = drop >= PLAYOUT_BIG_DROP
    state = _playout_state(row["fen"], moves, status, took_back)
    return {
        **state,
        "id": playout_id,
        "your_san": your_san,
        "your_uci": played.uci(),
        "reply": reply,
        "win_chance": round(scoring.win_percent(after), 1),
        "drop": round(drop, 1),
        "big_drop": big_drop,
        "result": status if state["finished"] else None,
        "held": held and after < MATE_THRESHOLD,
        "message": _playout_message(status, held, big_drop, state["can_take_back"], your_san),
    }


def _game_status(board: chess.Board, color: chess.Color) -> str:
    outcome = board.outcome(claim_draw=False)
    if outcome is None:
        drawn = board.is_repetition(3) or board.is_fifty_moves()
        return "drawn" if drawn else "playing"
    if outcome.winner is None:
        return "drawn"
    return "won" if outcome.winner == color else "lost"


def _playout_message(status: str, held: bool, big_drop: bool, take_back: bool, san: str) -> str:
    if status == "won":
        # Not "you kept the win": it may have been lost and won back on the way.
        return "You are clearly winning now. Well played." if held else "You won it this time."
    texts = {"drawn": "This one ends in a draw.", "lost": "This one is lost."}
    text = texts.get(status, "")
    if big_drop and not text:
        text = f"{san} lets a good part of your advantage go."
    if take_back and (big_drop or status in texts):
        text += " You can take it back once."
    return text.strip()
