"""From a username to a stored, analysed set of games: what "add a player" and "check for
new games" do, for the command line and the web app alike.

Every game is saved the moment it is finished, so stopping, a crash or a lost connection
only costs the game that was being looked at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from blab import analysis, openings, paths, sources
from blab.errors import UserFacingError
from blab.library import Library
from blab.models import AnalysisSettings, GameAnalysis, GameSource
from blab.sources import FetchResult

DEFAULT_GAMES = 25
REPEAT_GAMES = 100  # recent games searched for opening habits, without analysing them all
RUN_FOLDER_RE = re.compile(r"^(.+)_(\d{4})(\d\d)(\d\d)_\d{6}$")

ProgressCallback = Callable[[str, int, int, str], None]


@dataclass
class Update:
    """What one update did."""

    player: dict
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

    ``games`` replaces the download, for a PGN file or an old run. ``everything`` analyses
    games again that are already stored. The player is only created once there are games,
    so a mistyped name leaves nothing behind. ``progress`` gets the phases "fetching",
    "analyzing" and "repeats".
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
        fetched = _newest(games, max_games, time_class)

    player = lib.ensure_player(site, username, fetched.display_name or None)
    if on_player:
        on_player(player)
    update = Update(player, skipped_variants=fetched.skipped_variants)
    new: List[GameSource] = []
    seen: Set[Tuple[str, ...]] = set()
    for source in fetched.sources:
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

    def save(result: GameAnalysis) -> None:
        lib.save_game(player["id"], result)
        update.analyses.append(result)
        if on_game:
            on_game(result)
        report("analyzing", len(update.analyses), len(new), _label(result))

    settings = replace(settings, username=player["username"])
    if new and not stopped():
        report("analyzing", 0, len(new), "")
        analysis.run_analysis(settings, new, on_game=save, should_stop=should_stop)
    if update.new_games and not stopped():
        report("repeats", 0, 0, "Looking for habits in your openings")
        recent = fetched.sources
        if live:
            recent = _recent_games(site, username, time_class)
        update.repeats = _find_repeats(lib, player, settings, recent, stopped)
    update.stopped = stopped()
    return update


def _newest(
    games: FetchResult, max_games: Optional[int], time_class: Optional[str]
) -> FetchResult:
    kept = [
        s for s in games.sources if not time_class or analysis.time_class(s) == time_class
    ]
    if not kept:
        raise UserFacingError(f"There are no {time_class} games in there. Try any time control.")
    kept.sort(key=analysis.played_at, reverse=True)
    return replace(games, sources=kept[:max_games])


def _label(result: GameAnalysis) -> str:
    return f"{result.game_date} against {result.opponent or 'an unknown player'}"


def _recent_games(site: str, username: str, time_class: Optional[str]) -> List[GameSource]:
    try:
        return sources.fetch_games(site, username, REPEAT_GAMES, time_class).sources
    except UserFacingError:
        return []  # the stored games alone will do


def _find_repeats(
    lib: Library,
    player: dict,
    settings: AnalysisSettings,
    recent: Iterable[GameSource],
    stopped: Callable[[], bool],
) -> Optional[int]:
    games = {
        sources.game_identity(s): s for s in (*recent, *lib.stored_sources(player["id"]))
    }
    engine = analysis.open_engine(settings)
    try:
        found = openings.find_repeats(
            list(games.values()), player["username"], engine, should_stop=stopped
        )
    finally:
        analysis.quit_engine(engine)
    if stopped():
        return None  # a partial list would replace a complete one
    lib.save_repeats(player["id"], found)
    return len(found)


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
