"""The local library: one SQLite file with every player, game, mistake and practice card.

Each call opens its own short-lived connection, so Flask's request threads and the analysis
worker can share one ``Library`` object. Writes run in a single ``BEGIN IMMEDIATE``
transaction; WAL lets pages keep reading while an analysis is being saved.
"""

from __future__ import annotations

import io
import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import fields as dataclass_fields
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

import chess
import chess.pgn

from . import paths, progress
from .errors import UserFacingError
from .models import ANALYSIS_VERSION, CATEGORY_LABELS, GameAnalysis, GameSource, MoveFinding
from .sources import game_identity, game_key

SITES = ("chesscom", "lichess", "pgn")
REPEAT_CARDS = 5  # how many repeated opening mistakes become practice cards
ASKED = "asked"  # puzzle_type of a card the player asked for; analysis did not suggest it
MASTER_DAYS = 3  # clean on this many different days, or ...
MASTER_INTERVAL_DAYS = 21.0  # ... scheduled this far out
MASTERED_SQL = f"(correct_days >= {MASTER_DAYS} OR interval_days >= {MASTER_INTERVAL_DAYS})"

_SQL_TYPES = {"int": "INTEGER", "float": "REAL", "Optional[float]": "REAL"}
FINDING_FIELDS = [f.name for f in dataclass_fields(MoveFinding)]
_FINDING_COLUMNS = ", ".join(
    f"{f.name} {_SQL_TYPES.get(str(f.type), 'TEXT')}" for f in dataclass_fields(MoveFinding)
)

# AUTOINCREMENT: the id of something removed is never given out again, so a page or an analysis
# that still holds it finds nothing instead of somebody else's data.
_SCHEMA_V1 = (
    """
    CREATE TABLE players (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        site TEXT NOT NULL,
        username TEXT NOT NULL,
        username_key TEXT NOT NULL,
        display TEXT NOT NULL,
        puzzle_rating REAL,
        created_at REAL NOT NULL,
        UNIQUE (site, username_key)
    )
    """,
    """
    CREATE TABLE games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        game_key TEXT NOT NULL,
        site TEXT NOT NULL,
        url TEXT NOT NULL,
        played_at INTEGER NOT NULL,
        sort_at INTEGER NOT NULL,
        game_date TEXT NOT NULL,
        time_class TEXT NOT NULL,
        white TEXT NOT NULL,
        black TEXT NOT NULL,
        user_color TEXT NOT NULL,
        opponent TEXT NOT NULL,
        result TEXT NOT NULL,
        termination TEXT NOT NULL,
        user_rating INTEGER,
        opponent_rating INTEGER,
        eco TEXT NOT NULL,
        opening TEXT NOT NULL,
        moves_analyzed INTEGER NOT NULL,
        total_win_loss REAL NOT NULL,
        let_slip_ply INTEGER,
        pgn TEXT NOT NULL,
        error TEXT NOT NULL,
        analysis_version INTEGER NOT NULL,
        analyzed_at REAL NOT NULL,
        UNIQUE (player_id, game_key)
    )
    """,
    "CREATE INDEX idx_games_order ON games(player_id, sort_at)",
    # (game_id, ply) is unique so that a second analysis updates a finding in place and
    # links to it stay valid.
    f"""
    CREATE TABLE findings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        position_key TEXT NOT NULL,
        study_worthy INTEGER NOT NULL,
        {_FINDING_COLUMNS},
        UNIQUE (game_id, ply)
    )
    """,
    "CREATE INDEX idx_findings_position ON findings(player_id, position_key)",
    "CREATE INDEX idx_findings_category ON findings(player_id, category)",
    """
    CREATE TABLE repeats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        position_key TEXT NOT NULL,
        move_uci TEXT NOT NULL,
        rank INTEGER NOT NULL,
        count INTEGER NOT NULL,
        times_reached INTEGER NOT NULL,
        win_loss REAL NOT NULL,
        data TEXT NOT NULL,
        updated_at REAL NOT NULL,
        UNIQUE (player_id, position_key, move_uci)
    )
    """,
    """
    CREATE TABLE cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        position_key TEXT NOT NULL,
        fen TEXT NOT NULL,
        side TEXT NOT NULL,
        source TEXT NOT NULL,
        best_uci TEXT NOT NULL,
        solution_uci TEXT NOT NULL,
        category TEXT NOT NULL,
        puzzle_type TEXT NOT NULL DEFAULT '',
        finding_id INTEGER REFERENCES findings(id) ON DELETE SET NULL,
        repeat_id INTEGER REFERENCES repeats(id) ON DELETE SET NULL,
        puzzle_id TEXT,
        rating INTEGER,
        themes TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL,
        ease REAL NOT NULL DEFAULT 2.5,
        reps INTEGER NOT NULL DEFAULT 0,
        interval_days REAL NOT NULL DEFAULT 0,
        due REAL,
        attempts INTEGER NOT NULL DEFAULT 0,
        correct INTEGER NOT NULL DEFAULT 0,
        correct_days INTEGER NOT NULL DEFAULT 0,
        last_correct_day TEXT NOT NULL DEFAULT '',
        last_ts REAL,
        showing INTEGER NOT NULL DEFAULT 0,
        showing_state TEXT NOT NULL DEFAULT '',
        showing_step INTEGER NOT NULL DEFAULT 0,
        UNIQUE (player_id, position_key)
    )
    """,
    "CREATE INDEX idx_cards_due ON cards(player_id, active, due)",
    """
    CREATE TABLE attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        ts REAL NOT NULL,
        day TEXT NOT NULL,
        correct INTEGER NOT NULL,
        reason TEXT NOT NULL,
        move_uci TEXT NOT NULL,
        advanced INTEGER NOT NULL,
        category TEXT NOT NULL,
        source TEXT NOT NULL,
        rating INTEGER
    )
    """,
    "CREATE INDEX idx_attempts_day ON attempts(player_id, day)",
    "CREATE INDEX idx_attempts_card ON attempts(card_id, ts)",
    """
    CREATE TABLE playouts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id) ON DELETE CASCADE,
        fen TEXT NOT NULL,
        eval_cp INTEGER,
        ply INTEGER,
        status TEXT NOT NULL DEFAULT 'new',
        moves TEXT NOT NULL DEFAULT '',
        took_back INTEGER NOT NULL DEFAULT 0,
        tries INTEGER NOT NULL DEFAULT 0,
        wins INTEGER NOT NULL DEFAULT 0,
        last_ts REAL
    )
    """,
    """
    CREATE TABLE queues (
        player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
        day TEXT NOT NULL,
        scope TEXT NOT NULL,
        target INTEGER NOT NULL,
        fingerprint TEXT NOT NULL,
        entries TEXT NOT NULL,
        PRIMARY KEY (player_id, day, scope)
    )
    """,
)

# One entry per schema version, each a sequence of statements. Never edit a released entry;
# append the statements that turn the previous version into the next.
MIGRATIONS: List[Sequence[str]] = [
    _SCHEMA_V1,
    ("ALTER TABLE players ADD COLUMN checked_at REAL",),
]


def position_key(fen: str) -> str:
    """A position without its move counters, so the same position in two games is one card."""
    return chess.Board(fen).epd()


def local_day(now: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now).date().isoformat()


def _side(fen: str) -> str:
    return "white" if chess.Board(fen).turn == chess.WHITE else "black"


def _sort_time(played_at: int, game_date: str) -> int:
    """Epoch seconds used to order games; PGN files often have only a date."""
    if played_at:
        return int(played_at)
    try:
        year, month, day = (int(p) for p in game_date.replace("-", ".").split(".")[:3])
        return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())
    except (ValueError, OverflowError):
        return 0


def _rate(part: float, whole: float) -> Optional[float]:
    return round(part / whole, 4) if whole else None


class Library:
    """All stored data. Safe to share between threads; ``path`` defaults to the app folder."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else paths.home() / "library.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    # ---------- connections and schema ----------

    def _open(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA busy_timeout = 15000")
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error:
            con.close()
            raise
        return con

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        con = self._open()
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """A write transaction: everything inside is saved, or nothing is."""
        con = self._open()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.rollback()
                raise
            con.commit()
        finally:
            con.close()

    def _migrate(self) -> None:
        latest = len(MIGRATIONS)
        try:
            with self.read() as con:
                version = con.execute("PRAGMA user_version").fetchone()[0]
                if version == latest:
                    return
                con.execute("PRAGMA journal_mode = WAL")
            with self.write() as con:
                # Read again under the lock: another process may have just done this.
                version = con.execute("PRAGMA user_version").fetchone()[0]
                if version > latest:
                    raise UserFacingError(
                        f"{self.path} was made by a newer version of Blunder Lab. "
                        "Update Blunder Lab to open it."
                    )
                for statements in MIGRATIONS[version:]:
                    for statement in statements:
                        con.execute(statement)
                con.execute(f"PRAGMA user_version = {latest}")
        except sqlite3.DatabaseError as exc:
            raise UserFacingError(f"Could not open the library at {self.path}: {exc}") from exc

    # ---------- players ----------

    def players(self) -> List[dict]:
        """Every player with how much is stored, most recently analysed first."""
        now = time.time()
        with self.read() as con:
            rows = con.execute(
                """
                SELECT p.*,
                    (SELECT COUNT(*) FROM games g WHERE g.player_id = p.id AND g.error = '')
                        AS games,
                    (SELECT MAX(analyzed_at) FROM games g WHERE g.player_id = p.id)
                        AS last_analyzed_at,
                    (SELECT COUNT(*) FROM cards c WHERE c.player_id = p.id AND c.active = 1
                        AND c.due <= ?) AS due
                FROM players p
                ORDER BY COALESCE(last_analyzed_at, p.created_at) DESC, p.id DESC
                """,
                (now,),
            ).fetchall()
        return [_public_player(r) for r in rows]

    def get_player(self, player_id: int) -> Optional[dict]:
        with self.read() as con:
            row = con.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
        return _public_player(row) if row else None

    def find_player(self, site: str, username: str) -> Optional[dict]:
        with self.read() as con:
            row = con.execute(
                "SELECT * FROM players WHERE site = ? AND username_key = ?",
                (site, username.strip().casefold()),
            ).fetchone()
        return _public_player(row) if row else None

    def ensure_player(self, site: str, username: str, display: Optional[str] = None) -> dict:
        """Find or create a player. 'Anna' and 'anna' are one player, per site."""
        username = username.strip()
        if site not in SITES:
            raise UserFacingError(f"Unknown site: {site}")
        if not username:
            raise UserFacingError("Enter a username.")
        key = username.casefold()
        with self.write() as con:
            con.execute(
                "INSERT OR IGNORE INTO players (site, username, username_key, display, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (site, username, key, display or username, time.time()),
            )
            if display:
                con.execute(
                    "UPDATE players SET display = ? WHERE site = ? AND username_key = ?",
                    (display, site, key),
                )
            row = con.execute(
                "SELECT * FROM players WHERE site = ? AND username_key = ?", (site, key)
            ).fetchone()
        return _public_player(row)

    def mark_checked(self, player_id: int) -> None:
        """The site was asked for new games just now, whether or not there were any."""
        with self.write() as con:
            _update(con, "players", player_id, {"checked_at": time.time()})

    def remove_player(self, player_id: int) -> None:
        """Delete a player with all games, cards and practice history."""
        with self.write() as con:
            con.execute("DELETE FROM players WHERE id = ?", (player_id,))

    # ---------- games and findings ----------

    def known_game_keys(self, player_id: int) -> Set[str]:
        """Games that need no new analysis. Failed and outdated ones are left out."""
        with self.read() as con:
            return {
                r[0]
                for r in con.execute(
                    "SELECT game_key FROM games "
                    "WHERE player_id = ? AND error = '' AND analysis_version >= ?",
                    (player_id, ANALYSIS_VERSION),
                )
            }

    def stored_game(self, player_id: int, source: GameSource) -> Optional[dict]:
        """``{id, game_key, current}`` of this game if it is stored, even under another address.

        ``current`` is False when it should be analysed again.
        """
        key, identity = game_key(source), game_identity(source)
        with self.read() as con:
            row = con.execute(
                "SELECT * FROM games WHERE player_id = ? AND game_key = ?", (player_id, key)
            ).fetchone()
            if row is None:
                rows = con.execute(
                    "SELECT * FROM games WHERE player_id = ? "
                    "AND lower(trim(white)) = lower(?) AND lower(trim(black)) = lower(?)",
                    (player_id, identity[0], identity[1]),
                ).fetchall()
                row = next((r for r in rows if _identity_of(r["pgn"]) == identity), None)
        if row is None:
            return None
        current = not row["error"] and row["analysis_version"] >= ANALYSIS_VERSION
        return {"id": row["id"], "game_key": row["game_key"], "current": current}

    def move_game(self, game_id: int, source: GameSource) -> None:
        """Store a game under the address in ``source`` from now on."""
        changes = {"game_key": game_key(source)}
        if source.raw_game.get("url"):
            changes["url"] = str(source.raw_game["url"])
        with self.write() as con:
            _update(con, "games", game_id, changes)

    def save_game(self, player_id: int, analysis: GameAnalysis) -> int:
        """Store one analysed game and its cards; saving the same game again replaces it.

        Findings are matched by half-move and cards by position, so ids and practice history
        survive a new analysis. A failed analysis never overwrites a good one, and neither
        does one from an older version of the app.
        """
        headers = analysis.source.game.headers
        values = {
            "site": analysis.source.site,
            "url": analysis.url or "",
            "played_at": int(analysis.played_at or 0),
            "sort_at": _sort_time(analysis.played_at, analysis.game_date or ""),
            "game_date": analysis.game_date or "",
            "time_class": analysis.time_class or "",
            "white": headers.get("White", "?"),
            "black": headers.get("Black", "?"),
            "user_color": analysis.user_color,
            "opponent": analysis.opponent or "",
            "result": analysis.result or "unknown",
            "termination": analysis.termination or "",
            "user_rating": analysis.user_rating,
            "opponent_rating": analysis.opponent_rating,
            "eco": analysis.eco or "",
            "opening": analysis.opening or "",
            "moves_analyzed": analysis.moves_analyzed,
            "total_win_loss": float(analysis.total_win_loss),
            "let_slip_ply": analysis.let_slip_ply,
            "pgn": str(analysis.source.game),
            "error": analysis.error or "",
            "analysis_version": ANALYSIS_VERSION,
            "analyzed_at": time.time(),
        }
        with self.write() as con:
            old = con.execute(
                "SELECT id, error, analysis_version FROM games WHERE player_id = ? AND game_key = ?",
                (player_id, analysis.game_key),
            ).fetchone()
            if old and not old["error"]:
                if analysis.error or old["analysis_version"] > ANALYSIS_VERSION:
                    return old["id"]
            if old:
                game_id = old["id"]
                _update(con, "games", game_id, values)
            else:
                game_id = _insert(
                    con, "games", {"player_id": player_id, "game_key": analysis.game_key, **values}
                )

            findings = [] if analysis.error else analysis.findings
            touched = {
                r[0]
                for r in con.execute(
                    "SELECT position_key FROM findings WHERE game_id = ?", (game_id,)
                )
            }
            by_ply = {
                r["ply"]: r["id"]
                for r in con.execute("SELECT id, ply FROM findings WHERE game_id = ?", (game_id,))
            }
            for finding in findings:
                row = {name: getattr(finding, name) for name in FINDING_FIELDS}
                row["position_key"] = position_key(finding.fen)
                row["study_worthy"] = int(finding.study_worthy)
                touched.add(row["position_key"])
                if finding.ply in by_ply:
                    _update(con, "findings", by_ply.pop(finding.ply), row)
                else:
                    _insert(con, "findings", {"game_id": game_id, "player_id": player_id, **row})
            for finding_id in by_ply.values():  # no longer flagged
                con.execute("DELETE FROM findings WHERE id = ?", (finding_id,))

            self._sync_cards(con, player_id, touched)
            self._sync_playout(con, player_id, game_id, analysis)
        return game_id

    def _sync_playout(
        self, con: sqlite3.Connection, player_id: int, game_id: int, analysis: GameAnalysis
    ) -> None:
        if analysis.let_slip_fen and not analysis.error:
            old = con.execute(
                "SELECT id, fen FROM playouts WHERE game_id = ?", (game_id,)
            ).fetchone()
            values = {
                "fen": analysis.let_slip_fen,
                "eval_cp": analysis.let_slip_eval_cp,
                "ply": analysis.let_slip_ply,
            }
            if not old:
                _insert(con, "playouts", {"player_id": player_id, "game_id": game_id, **values})
            else:
                if old["fen"] != analysis.let_slip_fen:  # a half-played game no longer fits
                    values.update(status="new", moves="", took_back=0)
                _update(con, "playouts", old["id"], values)
        else:
            con.execute("DELETE FROM playouts WHERE game_id = ? AND tries = 0", (game_id,))

    def games(
        self,
        player_id: int,
        limit: int = 50,
        offset: int = 0,
        result: Optional[str] = None,
        time_class: Optional[str] = None,
        user_color: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[dict]:
        """Newest games first, with counts of what was found. The PGN is left out.

        ``search`` looks in the opponent's name and the opening.
        """
        where, params = _games_where(player_id, result, time_class, user_color, search)
        with self.read() as con:
            rows = con.execute(
                f"{_GAME_SELECT} WHERE {where} "
                "ORDER BY g.sort_at DESC, g.id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return [_without(r, "pgn", "sort_at") for r in rows]

    def count_games(self, player_id: int, **filters: Optional[str]) -> int:
        """How many games ``games`` would list with the same filters and no limit."""
        names = ("result", "time_class", "user_color", "search")
        where, params = _games_where(player_id, *(filters.get(name) for name in names))
        with self.read() as con:
            return con.execute(f"SELECT COUNT(*) FROM games g WHERE {where}", params).fetchone()[0]

    def game(self, game_id: int) -> Optional[dict]:
        """One game, including its PGN."""
        with self.read() as con:
            row = con.execute(f"{_GAME_SELECT} WHERE g.id = ?", (game_id,)).fetchone()
        return _without(row, "sort_at") if row else None

    def stored_sources(self, player_id: int, limit: Optional[int] = None) -> List[GameSource]:
        """Stored games as sources again, newest first, so nothing has to be downloaded twice."""
        with self.read() as con:
            rows = con.execute(
                "SELECT pgn, site, url, played_at, time_class FROM games WHERE player_id = ? "
                "ORDER BY sort_at DESC, id DESC LIMIT ?",
                (player_id, -1 if limit is None else limit),
            ).fetchall()
        sources = []
        for row in rows:
            game = chess.pgn.read_game(io.StringIO(row["pgn"]))
            if game is None:
                continue
            raw = {
                "url": row["url"],
                "end_time": row["played_at"],
                "time_class": row["time_class"],
            }
            sources.append(GameSource(game=game, raw_game=raw, site=row["site"]))
        return sources

    def findings(
        self,
        player_id: int,
        category: Optional[str] = None,
        kind: Optional[str] = None,
        game_id: Optional[int] = None,
        study_only: bool = False,
    ) -> List[dict]:
        """Flagged moves, newest game first and in move order within a game."""
        where, params = ["f.player_id = ?"], [player_id]
        for column, value in (("category", category), ("kind", kind), ("game_id", game_id)):
            if value is not None:
                where.append(f"f.{column} = ?")
                params.append(value)
        if study_only:
            where.append("f.study_worthy = 1")
        with self.read() as con:
            rows = con.execute(
                f"{_FINDING_SELECT} WHERE {' AND '.join(where)} "
                "ORDER BY g.sort_at DESC, g.id DESC, f.ply",
                params,
            ).fetchall()
        return [_finding_row(r) for r in rows]

    def finding(self, finding_id: int) -> Optional[dict]:
        with self.read() as con:
            row = con.execute(f"{_FINDING_SELECT} WHERE f.id = ?", (finding_id,)).fetchone()
        return _finding_row(row) if row else None

    def weaknesses(self, player_id: int) -> List[str]:
        """Categories by total win chance lost, biggest first; quiet mistakes always last."""
        with self.read() as con:
            rows = con.execute(
                "SELECT category FROM findings WHERE player_id = ? AND study_worthy = 1 "
                "GROUP BY category "
                "ORDER BY category = 'positional_other', SUM(win_loss) DESC, category",
                (player_id,),
            ).fetchall()
        return [r[0] for r in rows]

    # ---------- numbers over time ----------

    def trend(
        self, player_id: int, bucket: int = 10, time_class: Optional[str] = None
    ) -> List[dict]:
        """Rates for consecutive groups of ``bucket`` games, oldest group first.

        Groups are counted back from the newest game, so the latest one is always full and
        only the oldest can be short; ``games`` and ``moves`` give each group's sample size.
        """
        bucket = max(1, int(bucket))
        where, params = "player_id = ? AND error = '' AND moves_analyzed > 0", [player_id]
        if time_class:
            where += " AND time_class = ?"
            params.append(time_class)
        with self.read() as con:
            games = con.execute(
                "SELECT id, game_date, result, moves_analyzed, total_win_loss, user_rating "
                f"FROM games WHERE {where} ORDER BY sort_at DESC, id DESC",
                params,
            ).fetchall()
            found: Dict[int, Dict[str, int]] = {}
            for r in con.execute(
                "SELECT game_id, category, COUNT(*) AS n FROM findings "
                "WHERE player_id = ? AND study_worthy = 1 GROUP BY game_id, category",
                (player_id,),
            ):
                found.setdefault(r["game_id"], {})[r["category"]] = r["n"]
        out = []
        for start in range(0, len(games), bucket):
            group = games[start : start + bucket]
            moves = sum(g["moves_analyzed"] for g in group)
            categories: Dict[str, int] = {}
            for g in group:
                for category, n in found.get(g["id"], {}).items():
                    categories[category] = categories.get(category, 0) + n
            mistakes = sum(categories.values())
            results = {r: sum(g["result"] == r for g in group) for r in ("win", "draw", "loss")}
            decided = sum(results.values())
            out.append(
                {
                    "from_date": group[-1]["game_date"],
                    "to_date": group[0]["game_date"],
                    "games": len(group),
                    "moves": moves,
                    "mistakes": mistakes,
                    "mistakes_per_100": round(100 * mistakes / moves, 2),
                    "avg_win_loss": round(sum(g["total_win_loss"] for g in group) / moves, 3),
                    "wins": results["win"],
                    "draws": results["draw"],
                    "losses": results["loss"],
                    "win_rate": _rate(results["win"], decided),
                    "last_rating": next(
                        (g["user_rating"] for g in group if g["user_rating"]), None
                    ),
                    "categories": categories,
                }
            )
        out.reverse()
        return out

    def stats(self, player_id: int, now: Optional[float] = None) -> dict:
        """Totals with their sample sizes.

        ``attempts`` counts first tries: one per position and day, so the second look at a
        position that was just explained does not make the result look better. ``cards``
        leaves out Lichess puzzles that were never shown, or asking for more practice would
        make the mastered part shrink.

        ``winning_positions`` counts won games plus games where a clearly winning position
        was let slip. Whether a won game ever looked clearly winning is not stored, so the
        rate describes games, not positions.
        """
        today = local_day(now)
        moment = time.time() if now is None else now
        with self.read() as con:
            g = con.execute(
                """
                SELECT COUNT(*) AS games, COALESCE(SUM(moves_analyzed), 0) AS moves,
                    COALESCE(SUM(total_win_loss), 0) AS win_loss,
                    COALESCE(SUM(result = 'win'), 0) AS wins,
                    COALESCE(SUM(result = 'draw'), 0) AS draws,
                    COALESCE(SUM(result = 'loss'), 0) AS losses,
                    COALESCE(SUM(let_slip_ply IS NOT NULL), 0) AS let_slip
                FROM games WHERE player_id = ? AND error = ''
                """,
                (player_id,),
            ).fetchone()
            failed = con.execute(
                "SELECT COUNT(*) FROM games WHERE player_id = ? AND error != ''", (player_id,)
            ).fetchone()[0]
            kinds = dict(
                con.execute(
                    "SELECT kind, COUNT(*) FROM findings WHERE player_id = ? GROUP BY kind",
                    (player_id,),
                ).fetchall()
            )
            phases = con.execute(
                "SELECT phase, COUNT(*) AS mistakes, ROUND(SUM(win_loss), 1) AS win_loss, "
                "COUNT(DISTINCT game_id) AS games_affected FROM findings "
                "WHERE player_id = ? AND study_worthy = 1 GROUP BY phase",
                (player_id,),
            ).fetchall()
            c = con.execute(
                f"""
                SELECT COALESCE(SUM(source != 'lichess' OR due IS NOT NULL), 0) AS total,
                    COALESCE(SUM(due IS NOT NULL), 0) AS seen,
                    COALESCE(SUM(due <= ?), 0) AS due, COALESCE(SUM({MASTERED_SQL}), 0) AS mastered
                FROM cards WHERE player_id = ? AND active = 1
                """,
                (moment, player_id),
            ).fetchone()
            a = con.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(correct), 0) AS correct, "
                "COALESCE(SUM(day = ?), 0) AS today, "
                "COALESCE(SUM(day = ? AND correct), 0) AS correct_today "
                "FROM attempts a WHERE player_id = ? AND NOT EXISTS (SELECT 1 FROM attempts b "
                "WHERE b.card_id = a.card_id AND b.day = a.day AND b.id < a.id)",
                (today, today, player_id),
            ).fetchone()
            days = {
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT day FROM attempts WHERE player_id = ?", (player_id,)
                )
            }
        return {
            "games": g["games"],
            "games_failed": failed,
            "moves": g["moves"],
            "avg_win_loss": round(g["win_loss"] / g["moves"], 3) if g["moves"] else None,
            "wins": g["wins"],
            "draws": g["draws"],
            "losses": g["losses"],
            "findings": {k: kinds.get(k, 0) for k in ("inaccuracy", "mistake", "blunder")},
            "by_phase": {
                r["phase"] or "unknown": {
                    "mistakes": r["mistakes"],
                    "win_loss": r["win_loss"],
                    "games_affected": r["games_affected"],
                }
                for r in phases
            },
            "winning_positions": {
                "games": g["wins"] + g["let_slip"],
                "won": g["wins"],
                "let_slip": g["let_slip"],
                "rate": _rate(g["wins"], g["wins"] + g["let_slip"]),
            },
            "cards": {k: c[k] for k in ("total", "seen", "due", "mastered")},
            "attempts": a["n"],
            "attempts_correct": a["correct"],
            "attempts_today": a["today"],
            "correct_today": a["correct_today"],
            "practice_days": len(days),
            "streak_days": _streak(days, today),
        }

    # ---------- cards ----------

    def _sync_cards(
        self, con: sqlite3.Connection, player_id: int, keys: Iterable[str]
    ) -> None:
        """Make the cards for these positions match what the findings and repeats now say.

        The newest game with a puzzle at the position supplies the card's answer; without
        one, a top repeated opening mistake does. A card with neither is removed, or only
        set aside if it has been practised.
        """
        for key in keys:
            card = con.execute(
                "SELECT * FROM cards WHERE player_id = ? AND position_key = ?", (player_id, key)
            ).fetchone()
            asked = card is not None and card["puzzle_type"] == ASKED
            finding = con.execute(
                "SELECT f.* FROM findings f JOIN games g ON g.id = f.game_id "
                "WHERE f.player_id = ? AND f.position_key = ? "
                "AND (f.puzzle_type != '' OR (? AND f.study_worthy = 1)) "
                "AND f.best_move_uci != '' ORDER BY g.sort_at DESC, g.id DESC LIMIT 1",
                (player_id, key, asked),
            ).fetchone()
            repeat = con.execute(
                "SELECT * FROM repeats WHERE player_id = ? AND position_key = ? AND rank <= ? "
                "ORDER BY rank LIMIT 1",
                (player_id, key, REPEAT_CARDS),
            ).fetchone()
            if finding:
                values = _own_card(finding)
            elif repeat:
                data = json.loads(repeat["data"])
                same_move = con.execute(
                    "SELECT category FROM findings WHERE player_id = ? AND position_key = ? "
                    "AND your_move_uci = ? LIMIT 1",
                    (player_id, key, repeat["move_uci"]),
                ).fetchone()
                examples = data.get("examples") or [{}]
                values = {
                    "source": "repeat",
                    "fen": data["fen"],
                    "best_uci": data["best_uci"],
                    "solution_uci": data["best_uci"],
                    "category": same_move["category"] if same_move else "positional_other",
                    "puzzle_type": "safe",
                    "url": examples[0].get("url") or "",
                }
            elif card and card["source"] != "lichess":
                if card["attempts"]:
                    con.execute("UPDATE cards SET active = 0 WHERE id = ?", (card["id"],))
                else:
                    con.execute("DELETE FROM cards WHERE id = ?", (card["id"],))
                continue
            else:
                continue
            values["finding_id"] = finding["id"] if finding else None
            values["repeat_id"] = repeat["id"] if repeat else None
            values["active"] = 1
            self._store_card(con, player_id, key, card, values)

    def _store_card(
        self,
        con: sqlite3.Connection,
        player_id: int,
        key: str,
        card: Optional[sqlite3.Row],
        values: dict,
    ) -> int:
        """Create or update one card, carrying over practice from the old progress store."""
        if card is None or not card["attempts"]:
            username = con.execute(
                "SELECT username FROM players WHERE id = ?", (player_id,)
            ).fetchone()[0]
            old = progress.old_history(username, values["fen"], values["best_uci"])
            if old:
                values.update(old, correct_days=1 if old["reps"] else 0)
        if card is None:
            values.update(
                player_id=player_id,
                position_key=key,
                side=_side(values["fen"]),
                created_at=time.time(),
            )
            return _insert(con, "cards", values)
        if card["solution_uci"] != values["solution_uci"]:
            values.update(showing_state="", showing_step=0)  # the answer changed mid-showing
        _update(con, "cards", card["id"], values)
        return card["id"]

    def card_for_finding(self, finding_id: int) -> Optional[int]:
        """The practice card for a mistake, made now if the analysis did not make one.

        None for a small slip: there would be too little to find.
        """
        with self.write() as con:
            finding = con.execute(
                "SELECT * FROM findings WHERE id = ?", (finding_id,)
            ).fetchone()
            if finding is None:
                return None
            key = (finding["player_id"], finding["position_key"])
            card = con.execute(
                "SELECT * FROM cards WHERE player_id = ? AND position_key = ?", key
            ).fetchone()
            if card and card["active"]:
                return card["id"]
            if not finding["study_worthy"] or not finding["best_move_uci"]:
                return None
            values = {**_own_card(finding), "finding_id": finding_id, "active": 1}
            return self._store_card(con, *key, card, values)

    def add_lichess_card(self, player_id: int, puzzle: dict, category: str) -> Optional[int]:
        """A card for a Lichess puzzle, or None if the player already has this position."""
        key = position_key(str(puzzle["fen"]))
        solution = str(puzzle["solution_uci"])
        with self.write() as con:
            if con.execute(
                "SELECT 1 FROM cards WHERE player_id = ? AND position_key = ?", (player_id, key)
            ).fetchone():
                return None
            values = {
                "source": "lichess",
                "fen": str(puzzle["fen"]),
                "best_uci": solution.split()[0],
                "solution_uci": solution,
                "category": category,
                "puzzle_id": str(puzzle["puzzle_id"]),
                "rating": puzzle.get("rating"),
                "themes": str(puzzle.get("themes") or ""),
                "url": str(puzzle.get("url") or ""),
            }
            return self._store_card(con, player_id, key, None, values)

    def card(self, card_id: int) -> Optional[dict]:
        """One card with its answer. For server use; browsers get ``training.position``."""
        with self.read() as con:
            row = con.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        return dict(row) if row else None

    def cards(
        self,
        player_id: int,
        category: Optional[str] = None,
        source: Optional[str] = None,
        active_only: bool = True,
    ) -> List[dict]:
        where, params = ["player_id = ?"], [player_id]
        if category is not None:
            where.append("category = ?")
            params.append(category)
        if source is not None:
            where.append("source = ?")
            params.append(source)
        if active_only:
            where.append("active = 1")
        with self.read() as con:
            rows = con.execute(
                f"SELECT * FROM cards WHERE {' AND '.join(where)} ORDER BY id", params
            ).fetchall()
        return [dict(r) for r in rows]

    def attempts(self, player_id: int, limit: int = 100) -> List[dict]:
        """The practice log, newest first."""
        with self.read() as con:
            rows = con.execute(
                "SELECT * FROM attempts WHERE player_id = ? ORDER BY ts DESC, id DESC LIMIT ?",
                (player_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- repeated opening mistakes ----------

    def save_repeats(self, player_id: int, repeats: Sequence[dict]) -> None:
        """Replace the player's repeats with a new list (worst first) and update their cards."""
        now = time.time()
        with self.write() as con:
            old = {
                (r["position_key"], r["move_uci"]): r["id"]
                for r in con.execute("SELECT * FROM repeats WHERE player_id = ?", (player_id,))
            }
            touched = {key for key, _move in old}
            for rank, repeat in enumerate(repeats, start=1):
                key = position_key(repeat["fen"])
                touched.add(key)
                values = {
                    "rank": rank,
                    "count": repeat["count"],
                    "times_reached": repeat["times_reached"],
                    "win_loss": repeat["win_loss"],
                    "data": json.dumps(repeat),
                    "updated_at": now,
                }
                repeat_id = old.pop((key, repeat["move_uci"]), None)
                if repeat_id is not None:
                    _update(con, "repeats", repeat_id, values)
                else:
                    values.update(
                        player_id=player_id, position_key=key, move_uci=repeat["move_uci"]
                    )
                    _insert(con, "repeats", values)
            for repeat_id in old.values():
                con.execute("DELETE FROM repeats WHERE id = ?", (repeat_id,))
            self._sync_cards(con, player_id, touched)

    def repeats(self, player_id: int) -> List[dict]:
        with self.read() as con:
            rows = con.execute(
                "SELECT r.id, r.rank, r.data, c.id AS card_id FROM repeats r "
                "LEFT JOIN cards c ON c.repeat_id = r.id AND c.active = 1 "
                "WHERE r.player_id = ? ORDER BY r.rank",
                (player_id,),
            ).fetchall()
        return [_repeat_row(r) for r in rows]

    def repeat(self, repeat_id: int) -> Optional[dict]:
        with self.read() as con:
            row = con.execute(
                "SELECT r.id, r.rank, r.data, NULL AS card_id FROM repeats r WHERE r.id = ?",
                (repeat_id,),
            ).fetchone()
        return _repeat_row(row) if row else None

    # ---------- playouts ----------

    def playouts(self, player_id: int) -> List[dict]:
        """Winning positions the player let slip, newest game first."""
        with self.read() as con:
            rows = con.execute(
                f"{_PLAYOUT_SELECT} WHERE o.player_id = ? ORDER BY g.sort_at DESC, g.id DESC",
                (player_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def playout(self, playout_id: int) -> Optional[dict]:
        with self.read() as con:
            row = con.execute(f"{_PLAYOUT_SELECT} WHERE o.id = ?", (playout_id,)).fetchone()
        return dict(row) if row else None


_GAME_SELECT = """
SELECT g.*,
    (SELECT COUNT(*) FROM findings f WHERE f.game_id = g.id AND f.kind = 'inaccuracy')
        AS inaccuracies,
    (SELECT COUNT(*) FROM findings f WHERE f.game_id = g.id AND f.kind = 'mistake') AS mistakes,
    (SELECT COUNT(*) FROM findings f WHERE f.game_id = g.id AND f.kind = 'blunder') AS blunders,
    (SELECT COUNT(*) FROM findings f WHERE f.game_id = g.id AND f.study_worthy = 1)
        AS study_worthy
FROM games g
"""

_FINDING_SELECT = """
SELECT f.*, g.opponent, g.result, g.opening, g.user_rating, g.opponent_rating,
    (SELECT c.id FROM cards c WHERE c.player_id = f.player_id AND c.active = 1
        AND c.position_key = f.position_key) AS card_id
FROM findings f JOIN games g ON g.id = f.game_id
"""

_PLAYOUT_SELECT = """
SELECT o.*, g.opponent, g.game_date, g.time_class, g.result AS game_result, g.url, g.user_color
FROM playouts o JOIN games g ON g.id = o.game_id
"""


def _insert(con: sqlite3.Connection, table: str, values: dict) -> int:
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cursor = con.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(values.values()))
    return int(cursor.lastrowid)


def _update(con: sqlite3.Connection, table: str, row_id: int, values: dict) -> None:
    assignments = ", ".join(f"{name} = ?" for name in values)
    con.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", [*values.values(), row_id])


def _own_card(finding: sqlite3.Row) -> dict:
    return {
        "source": "own",
        "fen": finding["fen"],
        "best_uci": finding["best_move_uci"],
        "solution_uci": finding["solution_uci"] or finding["best_move_uci"],
        "category": finding["category"],
        "puzzle_type": finding["puzzle_type"] or ASKED,
        "url": finding["url"] or "",
    }


def _identity_of(pgn: str) -> Sequence[str]:
    game = chess.pgn.read_game(io.StringIO(pgn))
    return game_identity(GameSource(game=game)) if game else ()


def _games_where(
    player_id: int,
    result: Optional[str],
    time_class: Optional[str],
    user_color: Optional[str],
    search: Optional[str],
) -> Tuple[str, list]:
    where, params = ["g.player_id = ?"], [player_id]
    for column, value in (
        ("result", result),
        ("time_class", time_class),
        ("user_color", user_color),
    ):
        if value:
            where.append(f"g.{column} = ?")
            params.append(value)
    if search:
        where.append("(instr(lower(g.opponent), lower(?)) OR instr(lower(g.opening), lower(?)))")
        params += [search, search]
    return " AND ".join(where), params


def _without(row: sqlite3.Row, *names: str) -> dict:
    return {k: row[k] for k in row.keys() if k not in names}


def _public_player(row: sqlite3.Row) -> dict:
    return _without(row, "username_key")


def _finding_row(row: sqlite3.Row) -> dict:
    out = _without(row, "position_key")
    out["study_worthy"] = bool(out["study_worthy"])
    out["category_label"] = CATEGORY_LABELS.get(out["category"], out["category"])
    return out


def _repeat_row(row: sqlite3.Row) -> dict:
    return {
        **json.loads(row["data"]),
        "id": row["id"],
        "rank": row["rank"],
        "card_id": row["card_id"],
    }


def _streak(days: Set[str], today: str) -> int:
    """Practice days in a row up to today; not having practised yet today does not break it."""
    day = date.fromisoformat(today)
    if today not in days:
        day -= timedelta(days=1)
    count = 0
    while day.isoformat() in days:
        count += 1
        day -= timedelta(days=1)
    return count
