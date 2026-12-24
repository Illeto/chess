"""Get a player's games from Chess.com, Lichess or a PGN, all in one shape.

Whatever the site, a ``GameSource`` ends up with the same things in the same place:

* ``raw_game``: Chess.com's own JSON keys (``url``, ``pgn``, ``end_time``, ``time_class``,
  ``time_control``, ``rules``, ``white``/``black`` with ``username``, ``rating``, ``result``).
* PGN headers ``ECO``, ``Opening`` and ``Link`` (the game's address).

The only personal data sent anywhere is the username that was asked for.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AbstractSet, Dict, Iterable, Iterator, List, Optional, Tuple, Union

import chess
import chess.pgn

from blab.errors import UserFacingError
from blab.models import GameSource

USER_AGENT = "chess-blunder-lab/1.0 (local personal analysis tool)"
CHESSCOM_PLAYER_URL = "https://api.chess.com/pub/player/{username}"
CHESSCOM_ARCHIVES_URL = CHESSCOM_PLAYER_URL + "/games/archives"
LICHESS_GAMES_URL = "https://lichess.org/api/games/user/{username}"
LICHESS_USER_URL = "https://lichess.org/api/user/{username}"
TIMEOUT_SECONDS = 30

SITE_NAMES = {"chesscom": "Chess.com", "lichess": "Lichess", "pgn": "PGN file"}
TIME_CLASSES = ("bullet", "blitz", "rapid", "classical", "daily")
# Our (Chess.com's) names -> Lichess's. Asking for all of them leaves out variants.
_LICHESS_PERFS = {
    "bullet": "ultraBullet,bullet",
    "blitz": "blitz",
    "rapid": "rapid",
    "classical": "classical",
    "daily": "correspondence",
}
# Chess.com says "daily" and Lichess "correspondence" for the same thing.
_TIME_CLASS_ALIASES = {"correspondence": "daily", "ultrabullet": "bullet"}

_USERNAME_RES = {
    "chesscom": re.compile(r"[A-Za-z0-9_-]{2,40}"),
    "lichess": re.compile(r"[A-Za-z0-9_-]{2,30}"),
}
# What Lichess writes in a PGN Site header, old style and new (/game/). The other
# eight-letter pages must not be mistaken for a game id.
_LICHESS_GAME_RE = re.compile(
    r"^/(?:game/(?:export/)?)?(?!(?:training|analysis|practice|settings|features)\b)"
    r"([A-Za-z0-9]{8})(?:[A-Za-z0-9]{4})?(?:/(?:white|black))?/?$"
)
_CHESSCOM_GAME_RE = re.compile(
    r"/(?:game/(live|daily|computer)|(live|daily|computer)/game)/([A-Za-z0-9-]+)"
)
_STANDARD_VARIANTS = {"", "?", "standard", "chess", "normal", "classical"}

# Replaced by tests, so that they never touch the network.
urlopen = urllib.request.urlopen


@dataclass
class FetchResult:
    sources: List[GameSource] = field(default_factory=list)
    skipped_variants: int = 0  # chess960, crazyhouse, ... : the app cannot judge those
    already_known: int = 0  # inside the requested window, but in ``skip_keys``
    display_name: str = ""  # the username as the site spells it


# ---------- public functions ----------

def validate_username(site: str, username: str) -> str:
    """Return a clean username, or explain what is wrong with it."""
    _check_site(site)
    name = str(username or "").strip()
    # People paste their profile address, or write @name.
    name = re.sub(
        r"^(?:https?://)?(?:www\.)?(?:chess\.com/(?:[a-z]{2}/)?member|lichess\.org/@)/",
        "",
        name,
        flags=re.IGNORECASE,
    )
    name = re.split(r"[/?#]", name)[0] if site != "pgn" else name
    name = name.lstrip("@").strip()
    if not name:
        raise UserFacingError("Please enter a username.")
    if site == "pgn":
        if len(name) > 100 or not name.isprintable():
            raise UserFacingError("That player name is too long or has odd characters in it.")
        return name
    if not _USERNAME_RES[site].fullmatch(name):
        raise UserFacingError(
            f"{name[:60]!r} is not a {SITE_NAMES[site]} username. Usernames there have no "
            "spaces: only letters, numbers, - and _. Use your username, not your real "
            "name or email."
        )
    return name


def check_player(site: str, username: str, pgn: Optional[str] = None) -> None:
    """Raise if there is no such player, as cheaply as possible.

    For before the engine download, so that a mistyped name is not found out only after it.
    """
    name = validate_username(site, username)
    if pgn is not None:
        tags = re.findall(r'^\s*\[(?:White|Black)\s+"((?:[^"\\]|\\.)*)"', pgn, re.MULTILINE)
        players = Counter(re.sub(r"\\(.)", r"\1", tag).strip() for tag in tags)
        if players and name.lower() not in {player.lower() for player in players}:
            raise _nobody_called(name, players)
    elif _is_closed(_fetch_json(_account_url(site, name), site, name)):
        raise _closed_error(site, name)


def fetch_games(
    site: str,
    username: str,
    max_games: Optional[int],
    time_class: Optional[str] = None,
    months: Optional[int] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    newest_first: bool = True,
    skip_keys: AbstractSet[str] = frozenset(),
) -> FetchResult:
    """Fetch the player's newest ``max_games`` standard games that pass the filters.

    Games in ``skip_keys`` are counted, not returned. They still fill the window, so
    updating a player brings in what is new instead of digging ever further back.
    ``since``/``until`` are "YYYY-MM"; with ``newest_first=False`` the window starts at
    the oldest game instead.
    """
    if site not in ("chesscom", "lichess"):
        raise UserFacingError("Games can be fetched from Chess.com or Lichess.")
    name = validate_username(site, username)
    wanted = _clean_time_class(time_class)
    since = _parse_month(since).strftime("%Y-%m") if since else None
    until = _parse_month(until).strftime("%Y-%m") if until else None
    if max_games is not None and max_games <= 0:
        raise UserFacingError("The number of games must be 1 or more.")

    result = FetchResult(display_name=name)
    if site == "chesscom":
        games = _chesscom_games(name, wanted, months, since, until, newest_first, result)
    else:
        games = _lichess_games(
            name, wanted, months, since, until, newest_first, max_games, result
        )

    seen = 0
    for source in games:
        if seen == 0:
            result.display_name = _spelling(source.game, name)
        seen += 1
        if game_key(source) in skip_keys:
            result.already_known += 1
        else:
            result.sources.append(source)
        if max_games is not None and seen >= max_games:
            break
    games.close()  # hang up on a half-read download now, not when Python gets to it
    if seen == 0:
        _raise_no_games(site, name, wanted, bool(months or since or until), result)
    return result


def load_pgn(path_or_text: Union[str, Path], username: str) -> FetchResult:
    """Load a player's games from a PGN file, or from PGN text."""
    name = validate_username("pgn", username)
    text, archive_url = _read_pgn(path_or_text)
    result = FetchResult(display_name=name)
    others: Dict[str, int] = Counter()
    any_game = False
    for game in _iter_pgn(io.StringIO(text)):
        if not _has_moves(game):
            continue
        any_game = True
        if not is_user_game(game, name):
            for color in ("White", "Black"):
                others[game.headers.get(color, "?").strip()] += 1
            continue
        if not _is_standard(game):
            result.skipped_variants += 1
            continue
        if not result.sources:
            result.display_name = _spelling(game, name)
        result.sources.append(
            GameSource(
                game=game, raw_game=_raw_from_pgn(game), archive_url=archive_url, site="pgn"
            )
        )
    if result.sources:
        return result
    if not any_game:
        raise UserFacingError("There are no chess games in that PGN.")
    if result.skipped_variants:
        raise UserFacingError(
            f"All of {name}'s games in that PGN are variants. "
            "Blunder Lab only looks at standard chess."
        )
    raise _nobody_called(name, others)


def _nobody_called(name: str, players: Dict[str, int]) -> UserFacingError:
    known = [player for player in players if player not in ("", "?")]
    names = sorted(known, key=lambda player: -players[player])[:5]
    hint = f" It has games by: {', '.join(names)}." if names else ""
    return UserFacingError(f"No games by {name!r} in that PGN.{hint}")


def game_key(source: GameSource) -> str:
    """Stable identity of a game: its address, else a hash of players, date and moves."""
    headers = source.game.headers
    for value in (source.raw_game.get("url"), headers.get("Link"), headers.get("Site")):
        url = _game_url(str(value or ""))
        if url:
            return url
    moves = " ".join(move.uci() for move in source.game.mainline_moves())
    parts = [headers.get(tag, "?").strip().lower() for tag in ("White", "Black", "Date")]
    parts += [headers.get("FEN", ""), moves]
    return "pgn:" + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:32]


def game_identity(source: GameSource) -> Tuple[str, ...]:
    """The game itself: players, date and moves, whatever address it is stored under.

    Chess.com gives a game one address in its own list and another inside the PGN, so
    ``game_key`` alone takes an old export and a fresh download for two games.
    """
    headers = source.game.headers
    names = [headers.get(tag, "?").strip().casefold() for tag in ("White", "Black", "Date")]
    return (*names, " ".join(move.uci() for move in source.game.mainline_moves()))


def is_user_game(game: chess.pgn.Game, username: str) -> bool:
    user = username.strip().lower()
    return user in (
        game.headers.get("White", "").strip().lower(),
        game.headers.get("Black", "").strip().lower(),
    )


# ---------- Chess.com ----------

def _chesscom_games(
    username: str,
    time_class: Optional[str],
    months: Optional[int],
    since: Optional[str],
    until: Optional[str],
    newest_first: bool,
    result: FetchResult,
) -> Iterator[GameSource]:
    """Yield games in order, opening one monthly archive at a time (only as needed)."""
    listing_url = CHESSCOM_ARCHIVES_URL.format(username=urllib.parse.quote(username.lower()))
    data = _fetch_json(listing_url, "chesscom", username)
    listed = data.get("archives")
    archives = [str(item) for item in listed] if isinstance(listed, list) else []
    archives = _filter_archives(archives, months, since, until)
    for archive_url in reversed(archives) if newest_first else archives:
        month = _fetch_json(archive_url, "chesscom", username).get("games")
        rows = [raw for raw in month if isinstance(raw, dict)] if isinstance(month, list) else []
        rows.sort(key=lambda raw: _int(raw.get("end_time")) or 0, reverse=newest_first)
        for raw in rows:
            if time_class and raw.get("time_class") != time_class:
                continue
            if raw.get("rules", "chess") != "chess":
                result.skipped_variants += 1
                continue
            game = _first_game(raw.get("pgn"))
            if game is None or not _has_moves(game) or not is_user_game(game, username):
                continue
            # A daily game's PGN carries a different address than the site's own list;
            # use one, so an exported PGN is recognised as the same game later.
            url = str(raw.get("url") or "")
            if _game_url(url):
                old_tag = f'[Link "{game.headers.get("Link", "")}"]'
                raw["pgn"] = str(raw["pgn"]).replace(old_tag, f'[Link "{url}"]', 1)
                game.headers["Link"] = url
            _add_opening_header(game)
            yield GameSource(game=game, raw_game=raw, archive_url=archive_url, site="chesscom")


def _filter_archives(
    archives: List[str], months: Optional[int], since: Optional[str], until: Optional[str]
) -> List[str]:
    """``months`` counts months with games, so a player back from a break gets some."""

    def month(url: str) -> str:
        return "-".join(url.rstrip("/").split("/")[-2:])

    kept = sorted(archives, key=month)
    if since:
        kept = [url for url in kept if month(url) >= since]
    if until:
        kept = [url for url in kept if month(url) <= until]
    if months and not since:
        kept = kept[-months:]
    return kept


# ---------- Lichess ----------

def _lichess_games(
    username: str,
    time_class: Optional[str],
    months: Optional[int],
    since: Optional[str],
    until: Optional[str],
    newest_first: bool,
    max_games: Optional[int],
    result: FetchResult,
) -> Iterator[GameSource]:
    base = LICHESS_GAMES_URL.format(username=urllib.parse.quote(username))
    first_ms, last_ms = _month_window(months, since, until)
    perfs = _LICHESS_PERFS[time_class] if time_class else ",".join(_LICHESS_PERFS.values())
    while True:
        params = {
            "perfType": perfs,
            "clocks": "true",
            "opening": "true",
            "sort": "dateDesc" if newest_first else "dateAsc",
        }
        if max_games:
            params["max"] = str(max_games)
        if first_ms is not None:
            params["since"] = str(first_ms)
        if last_ms is not None:
            params["until"] = str(last_ms)
        got = skipped = 0
        edge = None
        for game in _stream_pgn(f"{base}?{urllib.parse.urlencode(params)}", username):
            got += 1
            edge = _header_time(game, "UTCDate", "UTCTime") or edge
            if not _is_standard(game):
                skipped += 1
                result.skipped_variants += 1
                continue
            if not _has_moves(game) or not is_user_game(game, username):
                skipped += 1
                continue
            yield GameSource(game=game, raw_game=_raw_from_pgn(game), archive_url=base, site="lichess")
        # Games from a custom position or without moves count towards ``max`` but not for us: ask for the
        # next stretch. (When the window is full the caller has already stopped us.)
        if not max_games or got < max_games or not skipped or edge is None:
            return
        if newest_first:
            last_ms = edge * 1000 - 1
        else:
            first_ms = (edge + 1) * 1000


def _month_window(
    months: Optional[int], since: Optional[str], until: Optional[str]
) -> Tuple[Optional[int], Optional[int]]:
    """The filters as Lichess wants them: first and last moment in epoch milliseconds."""
    first = last = None
    if since:
        first = _parse_month(since)
    elif months:
        base = _parse_month(until) if until else datetime.now(timezone.utc)
        index = base.year * 12 + base.month - 1 - (months - 1)
        first = datetime(max(index // 12, 1970), index % 12 + 1, 1, tzinfo=timezone.utc)
    if until:
        start = _parse_month(until)
        last = (start + timedelta(days=32)).replace(day=1)
    return (
        int(first.timestamp() * 1000) if first else None,
        int(last.timestamp() * 1000) - 1 if last else None,
    )


# ---------- one shape for every game ----------

def _raw_from_pgn(game: chess.pgn.Game) -> Dict[str, object]:
    """Build Chess.com-shaped JSON from PGN headers, and add a ``Link`` header.

    ``end_time`` is the start time when the PGN has nothing better (Lichess does not say
    when a game ended); it is used for ordering and dates, not for durations.
    """
    headers = game.headers
    url = _game_url(headers.get("Link", "")) or _game_url(headers.get("Site", ""))
    if url:
        headers["Link"] = url
    _add_opening_header(game)
    raw: Dict[str, object] = {
        "rules": "chess",
        "time_control": headers.get("TimeControl", ""),
        "time_class": _time_class(headers.get("TimeControl", ""), headers.get("Event", ""), url),
        "end_time": _header_time(game, "EndDate", "EndTime")
        or _header_time(game, "UTCDate", "UTCTime")
        or _header_time(game, "Date", "UTCTime")
        or 0,
    }
    if url:
        raw["url"] = url
    results = _player_results(game)
    for color in ("white", "black"):
        player: Dict[str, object] = {
            "username": headers.get(color.capitalize(), "?"),
            "result": results[color],
        }
        rating = _int(headers.get(f"{color.capitalize()}Elo", ""))
        if rating:
            player["rating"] = rating
        raw[color] = player
    return raw


def _player_results(game: chess.pgn.Game) -> Dict[str, str]:
    """How the game ended for each side, in Chess.com's words ("" when unknown)."""
    result = game.headers.get("Result", "*")
    reason = game.headers.get("Termination", "").lower()
    final = game.end().board()
    if result == "1/2-1/2":
        if final.is_stalemate():
            word = "stalemate"
        elif final.is_insufficient_material():
            word = "insufficient"
        elif "time" in reason:
            word = "timevsinsufficient"
        elif "repetition" in reason:
            word = "repetition"
        else:
            word = "agreed"
        return {"white": word, "black": word}
    if result not in ("1-0", "0-1"):
        return {"white": "", "black": ""}
    if final.is_checkmate() or "checkmate" in reason:
        word = "checkmated"
    elif "time" in reason:
        word = "timeout"
    elif "abandon" in reason:
        word = "abandoned"
    elif "resign" in reason or reason == "normal":  # Lichess: neither mate nor time
        word = "resigned"
    else:
        word = "lose"
    if result == "1-0":
        return {"white": "win", "black": word}
    return {"white": word, "black": "win"}


def _time_class(time_control: str, event: str, url: str) -> str:
    """Name the speed. The two sites draw the lines differently, so go by the site."""
    match = re.fullmatch(r"(\d+)(?:\+(\d+(?:\.\d+)?))?", time_control.strip())
    if not match:
        if "/" in time_control or "correspondence" in event.lower():
            return "daily"
        return ""
    estimate = int(match.group(1)) + 40 * float(match.group(2) or 0)
    if estimate < 180:
        return "bullet"
    if "lichess.org" in url:
        if estimate < 480:
            return "blitz"
        return "rapid" if estimate < 1500 else "classical"
    return "blitz" if estimate < 600 else "rapid"


def _add_opening_header(game: chess.pgn.Game) -> None:
    """Chess.com only gives an opening's web address; turn that into a readable name."""
    if game.headers.get("Opening", "?") not in ("", "?"):
        return
    match = re.search(r"/openings/([^/?#]+)", game.headers.get("ECOUrl", ""))
    if not match:
        return
    slug = urllib.parse.unquote(match.group(1))
    slug = re.split(r"-(?=\d+\.)", slug)[0]  # drop the trailing move list
    slug = re.sub(r"\.\.\.[A-Za-z0-9].*$", "", slug)
    name = slug.replace("-", " ").strip()
    # The address drops apostrophes ("Kings Gambit").
    name = re.sub(r"\b(King|Queen|Bishop|Petrov|Alekhine|Bird)s\b", r"\1's", name)
    name = name.replace("Van t ", "Van 't ")
    if name:
        game.headers["Opening"] = name


def _game_url(value: str) -> str:
    """The game's address in one spelling, or "" if this is not a web address of a game."""
    try:
        parts = urllib.parse.urlsplit(value.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host or not parts.path.strip("/"):
        return ""
    if host == "lichess.org" or host.endswith(".lichess.org"):
        match = _LICHESS_GAME_RE.match(parts.path)
        return f"https://lichess.org/{match.group(1)}" if match else ""
    if host == "chess.com" or host.endswith(".chess.com"):
        match = _CHESSCOM_GAME_RE.search(parts.path)
        if not match:
            return ""
        return f"https://www.chess.com/game/{match.group(1) or match.group(2)}/{match.group(3)}"
    # Elsewhere, only trust an address with a number in it to belong to a single game.
    if not re.search(r"\d", parts.path + parts.query):
        return ""
    return urllib.parse.urlunsplit(("https", host, parts.path, parts.query, ""))


def _is_standard(game: chess.pgn.Game) -> bool:
    return game.headers.get("Variant", "").strip().lower() in _STANDARD_VARIANTS


def _spelling(game: chess.pgn.Game, username: str) -> str:
    for color in ("White", "Black"):
        player = game.headers.get(color, "").strip()
        if player.lower() == username.lower():
            return player
    return username


def _header_time(game: chess.pgn.Game, date_tag: str, time_tag: str) -> Optional[int]:
    date = game.headers.get(date_tag, "").replace("-", ".").replace("/", ".")
    match = re.match(r"\d\d:\d\d:\d\d", game.headers.get(time_tag, ""))
    clock = match.group(0) if match else "00:00:00"
    try:
        moment = datetime.strptime(f"{date} {clock}", "%Y.%m.%d %H:%M:%S")
        return max(0, int(moment.replace(tzinfo=timezone.utc).timestamp()))
    except (ValueError, OverflowError):
        return None


# ---------- reading PGN ----------

def _iter_pgn(handle: Iterable[str]) -> Iterator[chess.pgn.Game]:
    while True:
        game = chess.pgn.read_game(handle)  # type: ignore[arg-type]
        if game is None:
            return
        yield game


def _has_moves(game: chess.pgn.Game) -> bool:
    return game.next() is not None  # aborted games have none, and nothing to learn from


def _first_game(text: object) -> Optional[chess.pgn.Game]:
    if not isinstance(text, str) or not text.strip():
        return None
    return next(_iter_pgn(io.StringIO(text)), None)


def _read_pgn(path_or_text: Union[str, Path]) -> Tuple[str, str]:
    """Return (text, where it came from). A string is text if it looks like a PGN."""
    if isinstance(path_or_text, str):
        stripped = path_or_text.lstrip("\ufeff \t\r\n")
        if not stripped:
            raise UserFacingError("That PGN is empty.")
        if "\n" in stripped or stripped.startswith("[") or re.match(r"1\s*\.", stripped):
            return stripped, ""
    path = Path(path_or_text).expanduser()
    try:
        data = path.read_bytes()
    except (FileNotFoundError, ValueError):
        raise UserFacingError(f"PGN file does not exist: {path}") from None
    except OSError as exc:
        raise UserFacingError(f"Could not read {path}: {exc.strerror or exc}") from exc
    return decode_pgn(data), path.resolve().as_uri()


def decode_pgn(data: bytes) -> str:
    """Older chess programs save PGN in the Windows encoding rather than UTF-8."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


# ---------- web requests ----------

def _open(url: str, site: str, username: str, accept: str):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        return urlopen(request, timeout=TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise _http_error(exc.code, site, username) from exc
    except (OSError, http.client.HTTPException) as exc:  # URLError is an OSError
        raise _offline_error(site) from exc


def _fetch_json(url: str, site: str, username: str) -> Dict[str, object]:
    with _open(url, site, username, "application/json") as response:
        try:
            data = json.loads(response.read().decode("utf-8"))
        except (OSError, http.client.HTTPException) as exc:
            raise _offline_error(site) from exc
        except ValueError as exc:
            raise UserFacingError(
                f"{SITE_NAMES[site]} sent an answer that makes no sense. Try again in a few minutes."
            ) from exc
    return data if isinstance(data, dict) else {}


def _stream_pgn(url: str, username: str) -> Iterator[chess.pgn.Game]:
    """Read games as they arrive; Lichess sends about 20 a second."""
    with _open(url, "lichess", username, "application/x-chess-pgn") as response:
        with io.TextIOWrapper(response, encoding="utf-8", errors="replace") as text:
            try:
                yield from _iter_pgn(text)
            except (OSError, http.client.HTTPException) as exc:
                raise _offline_error("lichess") from exc


def _http_error(code: int, site: str, username: str) -> UserFacingError:
    name = SITE_NAMES[site]
    if code == 404:
        return UserFacingError(
            f"There is no {name} player called {username!r}. Check the spelling, "
            f"and that it is a {name} account."
        )
    if code == 410:
        return UserFacingError(f"The {name} account {username!r} is closed.")
    if code == 429:
        return UserFacingError(
            f"{name} says we asked too often. Wait a minute or two, then try again."
        )
    if code >= 500:
        return UserFacingError(f"{name} is having trouble right now. Try again in a few minutes.")
    return UserFacingError(f"{name} refused the request (error {code}). Try again later.")


def _offline_error(site: str) -> UserFacingError:
    return UserFacingError(
        f"Could not reach {SITE_NAMES[site]}. Check your internet connection and try again."
    )


def _raise_no_games(
    site: str, username: str, time_class: Optional[str], dated: bool, result: FetchResult
) -> None:
    """Say why nothing came back, and what to try instead."""
    if _account_closed(site, username):
        raise _closed_error(site, username)
    kind = f"{time_class} " if time_class else ""
    period = " in that period" if dated else ""
    message = f"{username} has no {kind}games on {SITE_NAMES[site]}{period}."
    if result.skipped_variants:
        message += f" ({result.skipped_variants} variant games were left out.)"
    tips = []
    if time_class:
        tips.append("choose any time control")
    if dated:
        tips.append("look further back")
    if tips:
        message += f" Try again, but {' or '.join(tips)}."
    else:
        message += " Play a few games there first, or load a PGN file."
    raise UserFacingError(message)


def _account_closed(site: str, username: str) -> bool:
    """Closed accounts can answer with an empty list of games, which would puzzle people."""
    try:
        return _is_closed(_fetch_json(_account_url(site, username), site, username))
    except UserFacingError:
        return False  # the plain "no games" message is still true


def _account_url(site: str, username: str) -> str:
    template = CHESSCOM_PLAYER_URL if site == "chesscom" else LICHESS_USER_URL
    return template.format(username=urllib.parse.quote(username.lower()))


def _closed_error(site: str, username: str) -> UserFacingError:
    return UserFacingError(
        f"The {SITE_NAMES[site]} account {username!r} is closed, so its games are not available."
    )


def _is_closed(data: Dict[str, object]) -> bool:
    return bool(data.get("disabled")) or str(data.get("status", "")).startswith("closed")


# ---------- small helpers ----------

def _check_site(site: str) -> None:
    if site not in SITE_NAMES:
        raise UserFacingError(f"Unknown site {site!r}. Use chesscom, lichess or pgn.")


def _clean_time_class(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    name = value.strip().lower()
    name = _TIME_CLASS_ALIASES.get(name, name)
    if name not in TIME_CLASSES:
        raise UserFacingError(f"Unknown time control {value!r}. Use one of: {', '.join(TIME_CLASSES)}.")
    return name


def _parse_month(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError) as exc:
        raise UserFacingError(f"Expected a month like 2025-03, got {value!r}.") from exc


def _int(value: object) -> Optional[int]:
    try:
        return int(str(value))
    except ValueError:
        return None
