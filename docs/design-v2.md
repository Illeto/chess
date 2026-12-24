# Blunder Lab v2: design

**Why.** Turn a player's own games into short daily practice they can trust, and make the
repo something a friend can download and use without being a developer.

**Goals.** Correct grading and honest labels; one place per player instead of per run;
a daily queue; visible progress; first launch needs a username and nothing else.
**Non-goals.** Hosting, accounts, engine analysis in the cloud, changing the board library.
**Must not happen.** Rejecting the answer the app itself shows; losing old practice history;
sending an answer to the browser before the player has moved; giving advice the data does
not support (e.g. "slow down": tested on real games, not supported).

**Approaches considered.** (1) Patch the per-run pages: cheapest, but due reviews stay
scattered over old runs. (2) *Chosen:* one local SQLite library per install, organised by
player, keeping the Flask + plain ES module stack. (3) Rewrite as a hosted or JS app: easiest
for friends, but needs accounts, storage and engine capacity.

## Modules

| File | Owns |
|---|---|
| `blab/models.py` | dataclasses shared by everything; categories |
| `blab/scoring.py` | win chances, mate encoding, severity, grading |
| `blab/analysis.py` | two-pass engine analysis of games |
| `blab/classify.py` | cause category + facts from engine lines |
| `blab/notes.py` | deterministic coaching text from facts (`aiwriter.py` may rephrase it) |
| `blab/profile.py`, `blab/lessons.py` | ranking of weaknesses; concept text |
| `blab/sources.py` | Chess.com, Lichess, PGN file -> `GameSource` |
| `blab/puzzledb.py`, `blab/pack/` | Lichess puzzles: bundled starter pack + optional download |
| `blab/library.py` | SQLite: players, games, findings, cards, attempts, playouts, repeats |
| `blab/training.py` | today's queue, scheduling, multi-step grading of a card |
| `blab/openings.py` | repeated opening mistakes |
| `blab/pipeline.py` | fetch, analyse and save a player's new games; import of version 1 runs |
| `blab/paths.py`, `blab/engine_install.py`, `blab/errors.py` | files, engine, errors |
| `blunder_lab.py` | CLI only |
| `web/app.py` | pages, request checks, error answers |
| `web/api.py` | the JSON API, described in [api.md](api.md) |
| `web/jobs.py`, `web/engine_pool.py` | background work; engines shared between requests |
| `web/server.py` | choosing a port, opening the browser, stopping |

## Scoring

* `win_percent(cp)` = 100 / (1 + exp(-0.00368208 * cp)), cp clamped to +/-1000.
* Always from the mover's side. Mate in N is `sign * (MATE_SCORE - N)`, MATE_SCORE = 100000;
  mate if `abs(cp) >= MATE_THRESHOLD` (90000).
* `win_loss = win_before - win_after`, never negative. Severity 5 / 10 / 15 points =
  inaccuracy / mistake / blunder (Lichess's cut-offs).
* Exception: throwing away a forced mate in <= 3 is at least a mistake even if still winning.
* **Study-worthy** = `win_loss >= 10` or a missed mate in <= 3. Only these count in the
  weakness ranking and can become puzzles.
* Two passes: quick depth (default 10), then flagged moves again before/after at depth 16
  (multipv 2 before) with final numbers from the second pass.
* Grading: the saved best move is always right. Otherwise right if win% drops <= 5 versus
  best, and if best mates in <= 3 the move must also force mate (mate-in-1 needs mate now).
  A move that keeps +8 or more without a mate in sight is searched 6 plies deeper (at most 5
  seconds) before it is refused. The analysis does the same before it reports a missed mate.
* Repeated opening mistakes are graded with 7.5 points instead of 5, because several moves are
  usually fine that early. The repeated move itself keeps the normal limit.

## Categories (decided by what the engine lines win or lose, then named)

Material is counted along a line until quiet, with pawn 1, knight 3, bishop 3, rook 5, queen 9.
Lines are read for 10 half-moves, and the same length is stored, so label and note agree.

Only what falls **soon** counts: a piece within the first 5 half-moves, a pawn within the first
3. On real games a deeper search confirmed nearly all of those, but only about half of what fell
later. A pawn that could be won counts if the first move takes it or the player was already at
least 0.5 ahead. What falls just as soon after the best move is not blamed on the move played.

1. `walked_into_mate`: now getting mated, was not mated and not already below -500 cp.
2. `missed_mate`: had a forced mate, gave it up.
3. Reply line loses >= 2: `allowed_fork`, `allowed_pin_skewer`, `allowed_discovered` only when
   that mechanism is what wins the material; `trade_counting_error` if the move was a capture
   that nets a loss; else `hung_piece`.
4. Best line wins >= 2: `missed_free_capture` (first move just takes it) or `missed_tactic`.
5. About a pawn either way: `dropped_pawn`.
6. `positional_other`, shown as "Quiet mistakes", never ranked first when anything else exists.
   It means "nothing clear enough to name", so its note never says that no material was lost.

After a wrong answer the page shows only the opponent's first move, so the text names a piece
only if it falls to that move or the opponent's next one. Otherwise it says that there is a
better move.

A small settled loss (two pieces for a rook, a queen for rook and bishop) also counts as a lost
piece when the move cost 20 points or more. Taking the right piece with the wrong one is not
"missed": it is a quiet mistake.

## Puzzles

`puzzle_type`: `win` (best beats second best by >= 10 points and mates or nets >= 2),
`safe` (played move cost >= 10 points and lost material or allowed mate: find any move that
keeps the position), or empty (report only). Position must not already be lost
(`eval_before_cp >= -50`). `solution_uci` holds alternating user/reply moves; it extends past
the first user move (max 3) only while the user's move stays clearly best (>= 10 points).

## Practice schedule

* A card is one position per player, keyed by FEN without move counters.
* The schedule advances only on a first try, without a hint, when the card is new or due.
* Wrong, shown or hinted: due again in 10 minutes, and repeated at the end of the session.
* Missed 3 times in a day: waits for another day, also when more practice is asked for.
* A reload continues the same try. A card that comes back after a miss gets one fresh try, and
  another only after a different card.
* Mastered: correct on 3 different days, or interval >= 21 days.
* Today: due cards, then new own positions, then Lichess puzzles for the same weakness near
  the player's level. Default 10.
* New own positions mix the three biggest weaknesses, roughly 2:1:1, so that one list is not
  ten of a kind. When one runs out the next moves up; `positional_other` always comes last.
* Lichess puzzles always ask for a good move, so for a mistake like a hanging piece they train
  the matching skill (`defensiveMove`, `hangingPiece`, `trappedPiece`). Forced mates are only
  used for the two mate groups. Hint and advice come from the puzzle's own themes.
* Lichess level starts near the player's rating and moves with results (aim: 75-80% right).
* Old `progress.db` history is carried over by looking up its key when a card is created.

## Friends

One folder (`~/.blunder_lab`, `BLAB_HOME`). `uv`-friendly package with a `blunder-lab` command;
`Start Blunder Lab.command` / `.bat` / `.sh` launchers. First-run page: install engine
(button, progress), username, site (Chess.com or Lichess), go. Bundled CC0 Lichess starter
pack. GPL-3.0-or-later, matching python-chess. Server answers only to its own host names.

Engine used: `--engine`, `$STOCKFISH_EXECUTABLE`, the app's own install, then `PATH`, so that
"Install it again" always helps. Every search has a time limit, because python-chess otherwise
waits for ever for an engine that hangs.

## Interfaces between modules

```python
# scoring.py
win_percent(cp: int) -> float
score_for_color(info, color) -> tuple[int, str]      # (cp, text)
terminal_score(board, color) -> tuple[int, str] | None
severity(cp_before, cp_after, settings) -> str | None
@dataclass Grade: correct: bool; verdict: str; win_drop: float; refutation_san: str; refutation_uci: str
grade_move(board, move, best_uci, engine | None, limit) -> Grade
#   verdict: plain words ("The best move.", "Also good.", "This lets Black win your rook on a1.")

# analysis.py
analyze_game(source, index, settings, engine) -> GameAnalysis
run_analysis(settings, sources, progress_cb=None, on_game=None, should_stop=None) -> list[GameAnalysis]
#   progress_cb(phase, done, total, label); on_game(GameAnalysis) after each game so callers can
#   save as they go. One failing game is recorded in .error and does not stop the rest.
write_outputs(settings, analyses, output_dir)         # report.md, blunders.csv, puzzles.csv, puzzles.pgn, raw_games.pgn

# notes.py
facts(finding: dict) -> dict; note(finding: dict) -> str   # finding = MoveFinding as dict / CSV row / library row
verdict(finding: dict) -> str    # "You were winning, now you are losing."

# profile.py
build_error_profile(rows, games: int = 0) -> list[dict]
#   per category: category,label,count,games_affected,win_loss,share,avg_win_loss,phases,motifs,examples

# lessons.py: CATEGORY_CONCEPTS[category] = {what, why, fix, habit}   (habit = one short line)

# sources.py
fetch_games(site, username, max_games, time_class=None, months=None, since=None, until=None,
            newest_first=True, skip_keys=frozenset()) -> FetchResult(sources, skipped_variants, already_known, display_name)
load_pgn(path_or_text, username) -> FetchResult
game_key(source) -> str                    # address, or a hash of the game
game_identity(source) -> tuple             # players, date, moves: the same under any address
validate_username(site, username) -> str
# All failures raise UserFacingError in plain words.

# puzzledb.py  (starter pack is unpacked on first use; no zstandard needed)
query(themes, limit, rating=None, exclude=frozenset(), db_path=None, seed=None) -> list[dict]
get(puzzle_id, db_path=None) -> dict | None
#   dict: puzzle_id, fen (solver to move), solution_uci, rating, themes, url
CATEGORY_THEMES: dict[category, list[str]]
status() -> dict(count, source)            # "starter" | "full"
download_and_build(...)

# library.py   Library(path=None) ; thread-safe; opens home()/library.db
players() ; get_player(player_id) ; ensure_player(site, username, display=None) -> dict(id, site, username, display, ...)
known_game_keys(player_id) -> set ; save_game(player_id, GameAnalysis) -> game_id   # idempotent; creates cards for puzzles
stored_game(player_id, source) -> dict | None      # also when it was saved under another address
games(player_id, limit, offset, result, time_class, user_color, search) ; count_games(player_id, **filters)
card_for_finding(finding_id) -> card id | None     # "try it": made on demand, only if study-worthy
findings(player_id, category=None, kind=None, game_id=None, study_only=False) ; finding(id)
trend(player_id, bucket=10) ; stats(player_id)
cards / attempts / playouts / repeats accessors used by training.py, openings.py, web
remove_player(player_id)

# training.py
today(lib, player_id, size=10, category=None, extra=False) -> list[card dict]   # makes Lichess cards as needed
today_summary(lib, player_id, category=None) -> dict(total, done, remaining)
position(lib, card_id, step=0, again=False) -> dict(fen, side, legal, ...)     # never contains the answer
answer(lib, card_id, move, step=0, hinted=False, first_try=True, engine=None, limit=None) -> dict
reveal(lib, card_id) ; hint(lib, card_id, step=0)
category_progress(lib, player_id) -> dict[category, dict(total, seen, mastered, due)]

# pipeline.py
update_player(lib, site, username, settings, games=None, max_games=25, ..., progress=None,
              on_player=None, on_game=None, should_stop=None) -> Update
#   Saves each game as it finishes. Looks for repeats only when there were new games.
old_runs(lib) -> list[dict] ; old_run_games(username, files) -> FetchResult

# openings.py
find_repeats(sources, username, engine, depth=12, min_count=2, min_loss=10.0, max_ply=20, should_stop=None) -> list[dict]
#   A move only counts if it changes how the game stands, for example from about even to worse.
```
