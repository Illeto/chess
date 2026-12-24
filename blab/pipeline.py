"""From a username to a stored, analysed set of games: what "add a player" and "check for
new games" do, for the command line and the web app alike.

Every game is saved the moment it is finished, so stopping, a crash or a lost connection
only costs the game that was being looked at.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

import chess.engine

from blab import analysis, openings, paths, sources
from blab.errors import UserFacingError
from blab.library import Library, position_key
from blab.models import AnalysisSettings, GameAnalysis, GameSource
from blab.sources import FetchResult

DEFAULT_GAMES = 25
REPEAT_GAMES = 100  # recent games searched for opening habits, without analysing them all
MAX_CRASHES = 3  # after this many engine crashes in a row the rest would only fail too
RUN_FOLDER_RE = re.compile(r"^(.+)_(\d{4})(\d\d)(\d\d)_\d{6}$")

ProgressCallback = Callable[[str, int, int, str], None]


@dataclass
class Update:
    """What one update did."""

    player: Optional[dict]  # None when it was stopped before a new player had any games
    analyses: List[GameAnalysis] = field(default_factory=list)
    already_known: int = 0
    skipped_variants: int = 0
    repeats: Optional[int] = None  # None when they were not searched for
    stopped: bool = False

    @property
    def new_games(self) -> int:
        return sum(1 for a in self.analyses if not a.error)

    @property
    def failed(self) -> int:
        return len(self.analyses) - self.new_games


def update_player(
    lib: Library,
    site: str,
    username: str,
    settings: AnalysisSettings,
    games: Optional[FetchResult] = None,
    max_games: Optional[int] = DEFAULT_GAMES,
    time_class: Optional[str] = None,
    months: Optional[int] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    everything: bool = False,
    progress: Optional[ProgressCallback] = None,
    on_player: Optional[Callable[[dict], None]] = None,
    on_game: Optional[Callable[[GameAnalysis], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Update:
    """Get the newest games, analyse and store the ones that are new, then look for habits.

    ``games`` replaces the download, for a PGN file or an old run. From those the newest
    ``max_games`` that are not stored yet are taken, so giving a long file again goes on to
    older games. ``everything`` analyses games again that are already stored. The player is
    only created once there are games, so a mistyped name leaves nothing behind.
    ``progress`` gets the phases "fetching", "analyzing" and "repeats".
    """
    report = progress or (lambda phase, done, total, label: None)
    stopped = should_stop or (lambda: False)
    username = sources.validate_username(site, username)
    live = games is None
    known = lib.find_player(site, username)
    if live:
        report("fetching", 0, 0, f"Getting games from {sources.SITE_NAMES[site]}")
        skip = lib.known_game_keys(known["id"]) if known and not everything else frozenset()
        fetched = sources.fetch_games(
            site, username, max_games, time_class, months, since, until, skip_keys=skip
        )
    else:
        fetched = _newest_first(games, time_class)
    if stopped():
        return Update(known, stopped=True)

    player = lib.ensure_player(site, username, fetched.display_name or None)
    if live:
        lib.mark_checked(player["id"])
    if on_player:
        on_player(player)
    update = Update(player, skipped_variants=fetched.skipped_variants)
    new: List[GameSource] = []
    seen: Set[Tuple[str, ...]] = set()
    for source in fetched.sources:
        if not live and max_games and len(new) >= max_games:
            break
        identity = sources.game_identity(source)
        if identity in seen:
            continue
        seen.add(identity)
        stored = lib.stored_game(player["id"], source)
        again = everything or not (stored and stored["current"])
        # The address in a download is the one the next download will have; and a game that
        # is analysed again must replace the stored one, not sit next to it.
        if stored and stored["game_key"] != sources.game_key(source) and (live or again):
            lib.move_game(stored["id"], source)
        if again:
            new.append(source)
        else:
            update.already_known += 1
    update.already_known += fetched.already_known

    crashes = 0

    def save(result: GameAnalysis) -> None:
        nonlocal crashes
        crashes = crashes + 1 if (result.error or "").startswith("Engine") else 0
        lib.save_game(player["id"], result)
        update.analyses.append(result)
        if on_game:
            on_game(result)
        report("analyzing", len(update.analyses), len(new), _label(result))

    settings = replace(settings, username=player["username"])
    if new and not stopped():
        report("analyzing", 0, len(new), "")
        analysis.run_analysis(
            settings, new, on_game=save, should_stop=lambda: stopped() or crashes >= MAX_CRASHES
        )
    engine_broke = crashes >= MAX_CRASHES or (crashes > 0 and not update.new_games)
    if (stopped() or engine_broke) and not known and not lib.stats(player["id"])["games"]:
        lib.remove_player(player["id"])
        update.player = None
    if engine_broke and not stopped():
        # Installing it again does not help while this variable names another one.
        chosen = os.environ.get("STOCKFISH_EXECUTABLE")
        fix = (
            f"STOCKFISH_EXECUTABLE is set to {chosen}: check it or remove it"
            if chosen
            else "Install it again in Settings"
        )
        raise UserFacingError(
            "The chess engine keeps stopping, so your games could not be checked. "
            f"{fix}, then try again. Games that were finished are saved."
        )
    if update.new_games and not stopped():
        report("repeats", 0, 0, "Looking for habits in your openings")
        recent = _recent_games(site, username, time_class) if live else None
        update.repeats = _find_repeats(
            lib,
            player,
            settings,
            fetched.sources[:REPEAT_GAMES] if recent is None else recent,
            complete=recent is not None and not time_class,
            stopped=stopped,
        )
    update.stopped = stopped()
    return update


def _newest_first(games: FetchResult, time_class: Optional[str]) -> FetchResult:
    kept = [
        s for s in games.sources if not time_class or analysis.time_class(s) == time_class
    ]
    if not kept:
        raise UserFacingError(f"There are no {time_class} games in there. Try any time control.")
    kept.sort(key=analysis.played_at, reverse=True)
    return replace(games, sources=kept)


def _label(result: GameAnalysis) -> str:
    return f"{result.game_date} against {result.opponent or 'an unknown player'}"


def _recent_games(
    site: str, username: str, time_class: Optional[str]
) -> Optional[List[GameSource]]:
    try:
        return sources.fetch_games(site, username, REPEAT_GAMES, time_class).sources
    except UserFacingError:
        return None


def _find_repeats(
    lib: Library,
    player: dict,
    settings: AnalysisSettings,
    recent: Iterable[GameSource],
    complete: bool,
    stopped: Callable[[], bool],
) -> Optional[int]:
    """Search these games and the stored ones; how many repeats the player has now.

    None when the search did not finish. The games are analysed and saved by then, so that
    is no reason to fail. Unless ``complete``, the games are only some of the recent ones,
    and the repeats known from others are kept.
    """
    games = {
        sources.game_identity(s): s for s in (*recent, *lib.stored_sources(player["id"]))
    }
    try:
        engine = analysis.open_engine(settings)
        try:
            found = openings.find_repeats(
                list(games.values()), player["username"], engine, should_stop=stopped
            )
        finally:
            analysis.quit_engine(engine)
    except (chess.engine.EngineError, asyncio.TimeoutError, UserFacingError):
        return None
    if stopped():
        return None  # a partial list would replace a complete one
    if not complete:
        found = _with_known(found, lib.repeats(player["id"]))
    lib.save_repeats(player["id"], found)
    return len(found)


def _with_known(found: List[dict], known: List[dict]) -> List[dict]:
    """Both lists as one; a repeat in both is taken from the search that saw it more often."""
    merged: Dict[Tuple[str, str], dict] = {}
    for repeat in (*found, *known):
        key = (position_key(repeat["fen"]), repeat["move_uci"])
        if key not in merged or repeat["count"] > merged[key]["count"]:
            merged[key] = {k: v for k, v in repeat.items() if k not in ("id", "rank", "card_id")}
    return sorted(merged.values(), key=lambda r: -r["count"] * r["win_loss"])


# ---------- games analysed by version 1 ----------


def old_runs(lib: Library) -> List[dict]:
    """Folders written by version 1, newest first, with how many of their games are new here."""
    found: Dict[str, dict] = {}
    for root in paths.legacy_dirs("analysis"):
        if root == paths.analysis_dir().resolve() or not root.is_dir():
            continue
        for folder in sorted(root.iterdir()):
            match = RUN_FOLDER_RE.match(folder.name)
            pgn = folder / "raw_games.pgn"
            if not match or not pgn.is_file() or folder.name in found:
                continue
            username, year, month, day = match.groups()
            try:
                games = sources.load_pgn(pgn, username).sources
            except UserFacingError:
                continue
            player = lib.find_player("chesscom", username)
            stored = [player and lib.stored_game(player["id"], s) for s in games]
            found[folder.name] = {
                "id": folder.name,
                "username": username,
                "date": f"{year}-{month}-{day}",
                "games": len(games),
                "new_games": sum(not (game and game["current"]) for game in stored),
                "path": pgn,
            }
    return sorted(found.values(), key=lambda run: run["date"], reverse=True)


def old_run_games(username: str, files: Iterable[Path]) -> FetchResult:
    """The games of several old runs of one player, as if they had just been fetched."""
    result = FetchResult(display_name="")
    for path in files:
        loaded = sources.load_pgn(path, username)
        result.sources += loaded.sources
        result.skipped_variants += loaded.skipped_variants
        result.display_name = loaded.display_name
    return result
