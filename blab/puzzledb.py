"""Lichess puzzles for topping up practice: a bundled starter pack, or the big download.

The starter pack (``blab/pack``, a few thousand puzzles) is unpacked to a small SQLite
file on first use, so practice works offline from the first minute. ``download_and_build``
replaces it with a much larger selection from the public Lichess puzzle file.

Stored positions already include the opponent's set-up move (Lichess puzzles start one
half-move early), so ``fen`` has the solver to move and ``solution_uci`` is
user, reply, user, ... like the solutions of the player's own puzzles.

zstandard is only needed for the big download.
"""

from __future__ import annotations

import csv
import heapq
import http.client
import io
import os
import random
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from contextlib import closing
from pathlib import Path
from typing import (
    AbstractSet,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
    Union,
)

import chess

from blab import pack, paths
from blab.errors import UserFacingError

DB_URL = "https://database.lichess.org/lichess_db_puzzle.csv.zst"
USER_AGENT = "chess-blunder-lab/1.0 (local personal analysis tool)"
# Stored in the file itself (PRAGMA user_version). Version 1 databases have 0 there and
# lack the full solution, so they are treated as if they were not installed.
SCHEMA_VERSION = 2

DEFAULT_MAX_RATING = 2000
MIN_POPULARITY = 85  # Lichess votes, -100..100
MIN_PLAYS = 200
MAX_USER_MOVES = 3
BAND = 100  # rating points per band
CAP_PER_BAND = 1200  # puzzles kept per theme and band; the file ends up around 47 MB

# How far from the asked rating to look, step by step, until there are enough puzzles.
_RATING_WINDOWS = (100, 200, 300, 500, 800, 1200, 4000)

# Cause category -> Lichess themes that train the same thing. A puzzle always asks for a
# good move, so for a mistake like leaving a piece hanging it trains the matching skill:
# defending (defensiveMove) and seeing what is loose. Forced mates only train the mate groups.
CATEGORY_THEMES: Dict[str, List[str]] = {
    "walked_into_mate": ["defensiveMove", "backRankMate", "smotheredMate", "hookMate"],
    "missed_mate": ["mateIn1", "mateIn2", "mateIn3"],
    "hung_piece": ["defensiveMove", "hangingPiece", "trappedPiece"],
    "allowed_fork": ["fork"],
    "allowed_pin_skewer": ["pin", "skewer"],
    "allowed_discovered": ["discoveredAttack", "doubleCheck"],
    "trade_counting_error": ["capturingDefender", "intermezzo"],
    "missed_free_capture": ["hangingPiece"],
    "missed_tactic": [
        "fork", "pin", "skewer", "discoveredAttack", "deflection", "attraction", "sacrifice",
    ],
    "dropped_pawn": ["pawnEndgame", "advancedPawn", "rookEndgame"],
    "positional_other": ["quietMove", "defensiveMove"],
}
KEEP_THEMES = {theme for themes in CATEGORY_THEMES.values() for theme in themes}
MATE_THEMES = {"mateIn1", "mateIn2", "mateIn3", "backRankMate", "smotheredMate", "hookMate"}


class Skill(NamedTuple):
    category: str  # the group whose advice fits
    label: str
    hint: str


# What a puzzle asks for, from its own themes; the first match wins.
_SKILLS: List[Tuple[AbstractSet[str], Skill]] = [
    (MATE_THEMES, Skill("missed_mate", "Checkmate", "There is a forced checkmate.")),
    ({"hangingPiece"}, Skill("missed_free_capture", "Free piece", "Something is not well protected.")),
    ({"fork"}, Skill("missed_tactic", "Fork", "Look for a fork.")),
    ({"skewer"}, Skill("missed_tactic", "Skewer", "Look for a skewer.")),
    ({"pin"}, Skill("missed_tactic", "Pin", "Look for a pin.")),
    ({"discoveredAttack", "doubleCheck"},
     Skill("missed_tactic", "Discovered attack", "Look for a discovered attack.")),
    ({"trappedPiece"}, Skill("missed_tactic", "Trapped piece", "One of their pieces is short of squares.")),
    ({"advancedPawn"}, Skill("missed_tactic", "Advanced pawn", "A pawn far up the board matters here.")),
    ({"defensiveMove"}, Skill("hung_piece", "Defending", "This one is about defending.")),
]
_OTHER_SKILL = Skill("missed_tactic", "Best move", "")
_PHASES = {"opening", "middlegame", "endgame"}

ProgressFn = Callable[[int, int], None]
_unpack_lock = threading.Lock()


class Puzzle(NamedTuple):
    puzzle_id: str
    fen: str  # solver to move, move counters reset
    solution_uci: str
    rating: int
    themes: str  # space separated Lichess names


# ---------- which file ----------

def default_db_path() -> Path:
    """Where the big download goes."""
    return paths.data_dir() / "puzzles.sqlite"


def available(db_path: Optional[Path] = None) -> bool:
    """Is there a usable *downloaded* database? (The starter pack is always there.)"""
    return _count(Path(db_path) if db_path else default_db_path()) > 0


def status() -> Dict[str, object]:
    """How many puzzles there are, and whether they are the "starter" pack or "full"."""
    count = _count(default_db_path())
    if count:
        return {"count": count, "source": "full"}
    return {"count": _count(starter_db_path()), "source": "starter"}


def starter_db_path() -> Path:
    """The unpacked starter pack, unpacking it first if needed.

    Named after its content, so a new version of the app with a new pack never has to
    replace a file another process is reading.
    """
    path = paths.data_dir() / f"starter-{pack.fingerprint()}.sqlite"
    if _count(path):
        return path
    with _unpack_lock:
        if not _count(path):
            _write_database(path, (Puzzle(*row) for row in pack.read()))
    return path


def _active_path(db_path: Optional[Path]) -> Optional[Path]:
    if db_path:
        return Path(db_path) if available(db_path) else None
    full = default_db_path()
    return full if _count(full) else starter_db_path()


def _connect(path: Path) -> sqlite3.Connection:
    """Read-only, so looking can neither create a file nor damage one."""
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _count(path: Path) -> int:
    """Puzzles in the file; 0 if it is missing, damaged or from version 1."""
    if not path.is_file():
        return 0
    try:
        with closing(_connect(path)) as con:
            if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                return 0
            return int(con.execute("SELECT value FROM meta WHERE key = 'count'").fetchone()[0])
    except (sqlite3.Error, TypeError, ValueError):
        return 0


# ---------- query ----------

def query(
    themes: Sequence[str],
    limit: int,
    rating: Optional[int] = None,
    exclude: AbstractSet[str] = frozenset(),
    db_path: Optional[Path] = None,
    seed: Union[int, str, None] = None,
) -> List[Dict[str, object]]:
    """Pick up to ``limit`` puzzles, taking turns between ``themes``.

    With a ``rating``, puzzles within 100 points come first, then 200, and so on.
    ``exclude`` holds puzzle ids already seen. The same ``seed`` gives the same puzzles.
    Checkmate puzzles are only picked when ``themes`` names a kind of checkmate.
    """
    wanted = list(dict.fromkeys(theme for theme in themes if theme))
    if not wanted or limit <= 0:
        return []
    path = _active_path(db_path)
    if path is None:
        return []
    mates_wanted = not MATE_THEMES.isdisjoint(wanted)
    rng = random.Random(seed)
    taken = set(exclude)
    found: List[Dict[str, object]] = []
    try:
        with closing(_connect(path)) as con:
            for window in _RATING_WINDOWS if rating is not None else (None,):
                streams = [_theme_stream(con, theme, rating, window, rng) for theme in wanted]
                for row in _take_turns(streams):
                    if row["puzzle_id"] in taken:
                        continue
                    taken.add(row["puzzle_id"])
                    if not mates_wanted and not MATE_THEMES.isdisjoint(row["themes"].split()):
                        continue
                    found.append(_row_to_dict(row))
                    if len(found) >= limit:
                        return found
    except sqlite3.Error as exc:
        raise _damaged(path) from exc
    return found


def skill(themes: str) -> Skill:
    """What a puzzle with these themes asks the player to do, for hints and advice."""
    names = set(themes.split())
    return next((found for wanted, found in _SKILLS if wanted & names), _OTHER_SKILL)


def get(puzzle_id: str, db_path: Optional[Path] = None) -> Optional[Dict[str, object]]:
    """Look one puzzle up. Without ``db_path`` both the download and the starter pack count."""
    candidates = [Path(db_path)] if db_path else [default_db_path(), None]
    for path in candidates:
        if path is None:
            path = starter_db_path()
        elif not _count(path):
            continue
        try:
            with closing(_connect(path)) as con:
                row = con.execute(
                    "SELECT * FROM puzzles WHERE puzzle_id = ?", [puzzle_id]
                ).fetchone()
        except sqlite3.Error as exc:
            raise _damaged(path) from exc
        if row:
            return _row_to_dict(row)
    return None


def _theme_stream(
    con: sqlite3.Connection,
    theme: str,
    rating: Optional[int],
    window: Optional[int],
    rng: random.Random,
) -> Iterator[sqlite3.Row]:
    """Puzzles of one theme in a random-looking order, read lazily from the index.

    Every row has a fixed scrambled number; starting at a random one and walking on
    gives random picks without sorting the whole theme.
    """
    found = con.execute("SELECT theme_id FROM themes WHERE name = ?", [theme]).fetchone()
    if not found:
        return
    if rating is None or window is None:
        low, high = 0, 9999
    else:
        low, high = rating - window, rating + window
    bands = [
        row[0]
        for row in con.execute(
            "SELECT DISTINCT band FROM puzzle_themes WHERE theme_id = ? AND band BETWEEN ? AND ?",
            [found[0], low // BAND, high // BAND],
        )
    ]
    rng.shuffle(bands)
    start = rng.getrandbits(32)

    def band_stream(band: int) -> Iterator[sqlite3.Row]:
        for part in (">= ?", "< ?"):
            # Not "yield from": abandoning it would close a cursor after its connection.
            for row in con.execute(
                "SELECT p.* FROM puzzle_themes t JOIN puzzles p ON p.id = t.id "
                f"WHERE t.theme_id = ? AND t.band = ? AND t.scramble {part} "
                "AND p.rating BETWEEN ? AND ? ORDER BY t.scramble",
                [found[0], band, start, low, high],
            ):
                yield row

    yield from _take_turns([band_stream(band) for band in bands])


def _take_turns(streams: List[Iterator[sqlite3.Row]]) -> Iterator[sqlite3.Row]:
    while streams:
        still_going = []
        for stream in streams:
            row = next(stream, None)
            if row is not None:
                yield row
                still_going.append(stream)
        streams = still_going


def _row_to_dict(row: sqlite3.Row) -> Dict[str, object]:
    return {
        "puzzle_id": row["puzzle_id"],
        "fen": row["fen"],
        "solution_uci": row["solution_uci"],
        "rating": row["rating"],
        "themes": row["themes"],
        "url": f"https://lichess.org/training/{row['puzzle_id']}",
    }


def _damaged(path: Path) -> UserFacingError:
    return UserFacingError(
        f"The puzzle file {path} cannot be read. Delete it and start Blunder Lab again."
    )


# ---------- build ----------

def select_rows(
    rows: Iterable[Sequence[str]],
    max_rating: int = DEFAULT_MAX_RATING,
    min_popularity: int = MIN_POPULARITY,
    min_plays: int = MIN_PLAYS,
    cap: int = CAP_PER_BAND,
) -> List[Sequence[str]]:
    """Choose rows of the Lichess file: well liked, well tested, evenly spread.

    At most ``cap`` per theme and rating band, picked by a scrambled id, so the choice
    spreads over the whole file and is the same every time.
    """
    heaps: Dict[Tuple[str, int], List[Tuple[int, str]]] = {}
    chosen: Dict[str, Sequence[str]] = {}
    uses: Dict[str, int] = {}
    for row in rows:
        try:
            rating, popularity, plays = int(row[3]), int(row[5]), int(row[6])
            themes = KEEP_THEMES.intersection(row[7].split())
        except (ValueError, IndexError):
            continue
        if not themes or rating > max_rating or popularity < min_popularity or plays < min_plays:
            continue
        if not 2 <= len(row[2].split()) <= 2 * MAX_USER_MOVES:
            continue
        puzzle_id = row[0]
        entry = (-_scramble(puzzle_id), puzzle_id)  # negative: heapq drops the smallest
        for theme in themes:
            heap = heaps.setdefault((theme, rating // BAND), [])
            if len(heap) < cap:
                heapq.heappush(heap, entry)
            elif entry > heap[0]:
                dropped = heapq.heapreplace(heap, entry)[1]
                uses[dropped] -= 1
                if not uses[dropped]:
                    del uses[dropped], chosen[dropped]
            else:
                continue
            uses[puzzle_id] = uses.get(puzzle_id, 0) + 1
            chosen[puzzle_id] = row
    return list(chosen.values())


def to_puzzle(row: Sequence[str]) -> Optional[Puzzle]:
    """Turn a Lichess row into a stored puzzle, or None if any move is not legal."""
    try:
        board = chess.Board(row[1])
        moves = row[2].split()
        board.push(board.parse_uci(moves[0]))
        fen = f"{board.epd(en_passant='fen')} 0 1"
        for uci in moves[1:]:
            board.push(board.parse_uci(uci))
        rating = int(row[3])
    except (ValueError, IndexError):
        return None
    if len(moves) < 2:
        return None
    themes = [theme for theme in row[7].split() if theme in KEEP_THEMES or theme in _PHASES]
    return Puzzle(row[0], fen, " ".join(moves[1:]), rating, " ".join(themes))


def build_from_rows(
    db_path: Path,
    rows: Iterable[Sequence[str]],
    max_rating: int = DEFAULT_MAX_RATING,
    **limits: int,
) -> int:
    """Build a database from Lichess rows (without the header). Returns puzzles kept."""
    chosen = select_rows(rows, max_rating=max_rating, **limits)
    return _write_database(Path(db_path), filter(None, map(to_puzzle, chosen)))


def download_and_build(
    db_path: Optional[Path] = None,
    max_rating: int = DEFAULT_MAX_RATING,
    progress_cb: Optional[ProgressFn] = None,
    url: str = DB_URL,
) -> int:
    """Download the Lichess puzzle file (about 300 MB) and keep a good selection.

    ``progress_cb(done, total)`` is for a progress bar: show ``done / total``.
    The old database stays in use until the new one is complete.
    """
    try:
        import zstandard
    except ImportError as exc:
        raise UserFacingError(
            "Downloading more puzzles needs one extra package. Install it with: "
            "python -m pip install zstandard"
        ) from exc

    path = Path(db_path) if db_path else default_db_path()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            size = int(response.headers.get("Content-Length") or 0)
            # Checking and writing the puzzles takes about as long as reading a fast download.
            total = size + size // 2
            counted = _CountingReader(response, total, progress_cb)
            reader = zstandard.ZstdDecompressor().stream_reader(counted, read_across_frames=True)
            with io.TextIOWrapper(reader, encoding="utf-8", newline="") as text:
                lines = csv.reader(text)
                next(lines, None)  # header
                chosen = select_rows(lines, max_rating=max_rating)
            if size and counted.done < size:  # a dropped connection just looks like the end
                raise ConnectionError("download ended early")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise UserFacingError(
            f"Lichess would not send the puzzle file (error {exc.code}). Try again later. "
            "The puzzles you already have still work."
        ) from exc
    except (OSError, http.client.HTTPException, zstandard.ZstdError, UnicodeDecodeError) as exc:
        raise UserFacingError(
            "The puzzle download did not finish. Check your internet connection and try "
            "again. The puzzles you already have still work."
        ) from exc

    def puzzles() -> Iterator[Puzzle]:
        for number, row in enumerate(chosen):
            if progress_cb and size and number % 2000 == 0:
                progress_cb(size + (total - size) * number // len(chosen), total)
            puzzle = to_puzzle(row)
            if puzzle:
                yield puzzle

    kept = _write_database(path, puzzles())
    if progress_cb:
        progress_cb(1, 1)
    return kept


class _CountingReader:
    """Reports how much of the download has been read."""

    def __init__(self, stream, total: int, progress_cb: Optional[ProgressFn]) -> None:
        self.stream = stream
        self.total = total
        self.progress_cb = progress_cb
        self.done = 0
        self.reported = 0

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.done += len(data)
        if self.progress_cb and self.total and self.done - self.reported >= 1_000_000:
            self.reported = self.done
            self.progress_cb(self.done, self.total)
        return data


def _scramble(puzzle_id: str) -> int:
    return zlib.crc32(puzzle_id.encode("utf-8"))


def _write_database(path: Path, puzzles: Iterable[Puzzle]) -> int:
    """Write a complete database next to ``path``, then swap it in with one rename.

    Readers therefore see the old file or the new one, never half of one, and two
    processes doing this at once cannot get in each other's way.
    """
    temp: Optional[Path] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=f"{path.stem}-", suffix=".tmp", dir=path.parent)
        os.close(handle)
        temp = Path(name)
        with closing(sqlite3.connect(str(temp))) as con:
            count = _fill(con, puzzles)
        if not count:
            raise UserFacingError("No puzzles matched, so nothing was changed.")
        _swap_in(temp, path)
        return count
    except (OSError, sqlite3.Error) as exc:
        raise UserFacingError(
            f"Could not write the puzzle file in {path.parent}: {exc}. "
            "Check that the disk is not full and that you may write there."
        ) from exc
    finally:
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass  # already renamed


def _fill(con: sqlite3.Connection, puzzles: Iterable[Puzzle]) -> int:
    # A crash loses only the temporary file, so skip the slow safety writes.
    con.executescript(
        """
        PRAGMA journal_mode = OFF;
        PRAGMA synchronous = OFF;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE themes (theme_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        CREATE TABLE puzzles (
            id INTEGER PRIMARY KEY,
            puzzle_id TEXT NOT NULL,
            fen TEXT NOT NULL,
            solution_uci TEXT NOT NULL,
            rating INTEGER NOT NULL,
            themes TEXT NOT NULL
        );
        CREATE TABLE puzzle_themes (
            theme_id INTEGER NOT NULL,
            band INTEGER NOT NULL,
            scramble INTEGER NOT NULL,
            id INTEGER NOT NULL,
            PRIMARY KEY (theme_id, band, scramble, id)
        ) WITHOUT ROWID;
        """
    )
    theme_ids = {theme: number for number, theme in enumerate(sorted(KEEP_THEMES), start=1)}
    con.executemany("INSERT INTO themes VALUES (?, ?)", [(n, t) for t, n in theme_ids.items()])
    links: List[Tuple[int, int, int, int]] = []
    count = 0
    for count, puzzle in enumerate(puzzles, start=1):
        con.execute("INSERT INTO puzzles VALUES (?, ?, ?, ?, ?, ?)", (count, *puzzle))
        scramble = _scramble(puzzle.puzzle_id)
        for theme in puzzle.themes.split():
            if theme in theme_ids:
                links.append((theme_ids[theme], puzzle.rating // BAND, scramble, count))
    links.sort()  # in key order the table comes out compact
    con.executemany("INSERT INTO puzzle_themes VALUES (?, ?, ?, ?)", links)
    con.execute("CREATE UNIQUE INDEX idx_puzzle_id ON puzzles(puzzle_id)")
    con.execute("INSERT INTO meta VALUES ('count', ?)", [str(count)])
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    return count


def _swap_in(temp: Path, path: Path) -> None:
    for attempt in range(20):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            # Windows refuses while someone is reading the old file; reads are short.
            if attempt == 19:
                raise
            time.sleep(0.1)
