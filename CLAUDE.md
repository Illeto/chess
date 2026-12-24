# CLAUDE.md

Guidance for Claude Code (claude.ai/code) when working in this repository.

## What this is

Blunder Lab: a local chess trainer. It fetches a player's games (Chess.com, Lichess or a PGN),
finds the costly moves with Stockfish, explains them, and turns them into daily practice in a
local web app. Users are beginner-level players and their friends, many not technical: they
start it by double-clicking a launcher and only type a username. All user-facing text is short,
plain English without engine jargon (no centipawns, no "eval").

## Commands

```bash
python3 -m pip install -r requirements.txt -r requirements-web.txt
python3 blunder_lab.py install-engine        # pinned, checksummed Stockfish into ~/.blunder_lab
python3 blunder_lab.py                       # the web app (same as `gui`)
python3 blunder_lab.py analyze --username <name> [--site lichess] [--pgn FILE]
python3 blunder_lab.py solve                 # today's practice in the terminal

python3 -m unittest discover                 # engine-backed tests skip without Stockfish
python3 -m unittest tests.test_scoring -v    # one file
ruff check --select E9,F .
node tests/e2e/run.cjs                       # whole app in Chromium; needs Playwright + Stockfish
```

Set `BLAB_HOME` to a scratch folder for any manual run, so the real library is not touched.
Offline smoke test:

```bash
export BLAB_HOME=$(mktemp -d)
python3 blunder_lab.py analyze --username sample_player --pgn tests/fixtures/sample_games.pgn --depth 6
printf 'quit\n' | python3 blunder_lab.py solve --no-engine
```

## Architecture

`docs/design-v2.md` has the module table, scoring rules, categories, schedule and the interface
between modules; `docs/api.md` documents every endpoint. Update them with the code.

- `blunder_lab.py`: CLI only. `blab/`: everything about chess and data, with no Flask.
  `web/`: Flask pages, JSON API, background jobs, and plain ES modules (no build step).
- `blab/pipeline.py` is the one path from a username to stored games, shared by CLI and web.
  Each game is saved the moment it is finished.
- `blab/library.py` is the single SQLite library, organised by player. `blab/training.py` holds
  the daily queue, spaced repetition and grading of cards.
- Errors meant for the user are raised as `UserFacingError` with one plain sentence.

## Rules that are easy to break

- **Point of view.** Every score is from the mover's side (`score_for_color`). Mixing sides
  silently inverts evaluations.
- **Winning chances, not centipawns.** Severity and grading use `win_percent`. Mate in N is
  `sign * (100000 - N)`.
- **The saved best move is always accepted**, and the player's original mistake should not be.
- **The answer never reaches the browser before the player has moved.** Legal moves and grading
  come from the server.
- **Notes only claim what the engine line shows, soon and clearly.** Otherwise use a neutral
  sentence. The optional AI model rephrases checked facts and never analyses a position.
- **`chess` stays below 2.0** until the code is moved over deliberately. `pyproject.toml`, the
  `requirements*.txt` files and `uv.lock` must agree.
- **No personal data in the repo.** Fixtures use synthetic games (`sample_player`) or bare
  positions, never real usernames or game links.
- The page has a strict security policy: no inline scripts or handlers, nothing from other
  servers. The app listens on 127.0.0.1 and checks Host and origin.
- Launchers (`Start Blunder Lab.bat`, `.command`, `start-blunder-lab.sh`) must work for someone
  who has never opened a terminal. The `.bat` keeps CRLF line endings (`.gitattributes`).

CI (`.github/workflows/ci.yml`) runs the tests and a real engine install on Linux, macOS and
Windows, plus the browser test on Linux, and repeats weekly to notice outside changes.
