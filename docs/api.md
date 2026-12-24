# API

What the pages can ask the server. The examples are real answers, made with the synthetic
games in `tests/fixtures/`; long lists are cut short with `...`.

## Rules

* Everything is JSON under `/api`. Ids are whole numbers, job ids are text.
* **Changing anything** (`POST`, `DELETE`): send `Content-Type: application/json`, with `{}`
  if there is nothing to say. Only a file upload is sent as `FormData`; do not set its
  content type yourself. Requests from other websites are refused with 403.
* **Errors** have a 4xx or 5xx status and always this shape. `error` can be shown to the
  player as it is; `code` is for the script.

  ```json
  {"error": "'e2e5' is not a legal move here.", "code": "not_possible"}
  ```

  | `code` | Status | Meaning |
  |---|---|---|
  | `not_possible` | 400 | expected problem, `error` says what (illegal move, bad username, ...) |
  | `bad_request` | 400, 405 | a field has a value it cannot have |
  | `pgn_missing` | 400 | this player's games come from a file: ask for one |
  | `too_small` | 400 | the mistake is only a small slip, there is nothing to practise |
  | `refused` | 403 | wrong host name, another website, or not JSON |
  | `not_found` | 404 | no such thing, or it belongs to another player |
  | `job_gone` | 404 | the server was restarted since; finished games are saved |
  | `engine_missing` | 409 | install the engine first |
  | `engine_ready` | 409 | it is installed already |
  | `too_big` | 413 | upload over 20 MB |
  | `engine_stuck` | 503 | the engine is installed but does not answer |
  | `bug` | 500 | ours |

* **Answers stay on the server** until the player has moved or asked. Lists of mistakes and
  the game view leave out the better move. These send it: a finished `answer`, `reveal`, one
  finding, one repeat, `ai-note`, and a game with `?answers=1`. Ask for those only when the
  player clicks something like "Show the better move".
* **Links**: `url` is an http or https address, or `""`. Show no link for `""`.
* Dates are `YYYY-MM-DD` (`????-??-??` if a PGN has none). `created_at`, `finished_at`,
  `last_ts` and `last_checked_at` are seconds since 1970.
* `side` is `"white"` or `"black"`. Moves are sent in two ways: `san` (`Nf3`) and `uci`
  (`g1f3`, `e7e8q`). `fen` next to a move is the board **after** it.
* `win_before`, `win_after`, `win_chance`: the player's own winning chances, 0 to 100.
  `verdict` says the same in words and is the better choice for the main flow.
* `site` is `chesscom`, `lichess` or `pgn`. `time_class` is `bullet`, `blitz`, `rapid`,
  `classical`, `daily`, or `""` when unknown.
* `category` is one of the keys in `blab/models.py` (`CATEGORY_LABELS`); a label always comes
  with it.

## Pages

| Address | Template | Extra values |
|---|---|---|
| `/` | none: goes to `/setup`, or to today for the player analysed last | |
| `/setup` | `setup.html` | |
| `/settings` | `settings.html` | |
| `/p/<id>/today` | `today.html` | `page` |
| `/p/<id>/practice` | `practice.html` | `page`; with `?category=hung_piece` also `category`, `category_label` |
| `/p/<id>/weaknesses`, `/games`, `/progress` | same name | `page` |
| `/p/<id>/games/<game id>` | `game.html` | `game_id` |
| `/p/<id>/playouts/<playout id>` | `playout.html` | `playout_id` |
| any problem | `error.html` | `message` |

Every template gets `players` (all, analysed last first) and `player` (one of them, or none),
in the form shown under [Players](#players). The security policy allows scripts and data only
from our own files: no inline `<script>`, no `onclick`, no outside fonts or images. Inline
styles are allowed.

## Start and set up

### `GET /api/status`

Everything a first page needs. `jobs` holds the work that is waiting or running, so a reload
can pick up its progress. `puzzles.source` is `starter` (included) or `full` (downloaded).
`ai_notes` says whether asking for an AI note is worth offering.

```json
{
  "version": "1.0.0",
  "engine": {"ready": true, "installing": false, "job_id": null},
  "puzzles": {"count": 11650, "source": "starter", "downloading": false, "job_id": null},
  "ai_notes": false,
  "players": [
    {
      "id": 1,
      "site": "chesscom",
      "username": "sample_player",
      "display": "sample_player",
      "site_name": "Chess.com",
      "can_update": true,
      "games": 4,
      "due": 0,
      "last_checked_at": 1798096515.5612075
    }
  ],
  "jobs": []
}
```

### `POST /api/engine/install`

Downloads Stockfish (about 80 MB) as a job of kind `engine`. 202 with the job, in the same
form as when adding a player. `{"again": true}` replaces one that is there but does not work.

### `POST /api/puzzles/download`

Downloads many more Lichess puzzles (about 300 MB) as a job of kind `puzzles`. The puzzles
that are there keep working meanwhile. When it is done, `result` is `{"puzzles": 296304}`.

## Players

### `GET /api/players`, `GET /api/players/<id>`

`{"players": [...]}` or `{"player": {...}}`. `due` counts positions that are due for review.
`can_update` is false for a player whose games came from a file. `last_checked_at` is when the
site was last asked for new games, also if there were none.

```json
{
  "player": {
    "id": 1,
    "site": "chesscom",
    "username": "sample_player",
    "display": "sample_player",
    "site_name": "Chess.com",
    "can_update": true,
    "games": 4,
    "due": 0,
    "last_checked_at": 1798096515.5612075
  }
}
```

### `POST /api/players`

Get a player's games and analyse the new ones. Also for a player who exists already.

| Field | |
|---|---|
| `username` | required; a pasted profile address works too |
| `site` | `chesscom` (default), `lichess`, or `pgn` for a name in a PGN file |
| `max_games` | 1 to 500, default 25: the newest ones; of a file, the newest that are not stored yet |
| `time_class` | leave out for all |
| `thoroughness` | `quick`, `normal` (default), `deep` |
| `pgn` | optional file, up to 20 MB, sent as `FormData`: use these games, download nothing |
| `install_engine` | `true`: install the engine first if it is missing |

202 with the new job. If the same player is being analysed already, 200 with that job and
`already_running: true`. The player appears in the library once the games are found, so a
mistyped name fails the job and leaves nothing behind.

Without an engine the answer is `engine_missing`, or with `install_engine` the name is looked up
at once (an error if there is no such player) and `engine_job` is the installation that the
analysis waits for. It is null when the engine is there.

```json
{
  "job": {
    "id": "f60712210a0e",
    "kind": "analysis",
    "status": "queued",
    "phase": "queued",
    "done": 0,
    "total": 0,
    "label": "",
    "seconds_left": null,
    "cancelling": false,
    "error": null,
    "result": null,
    "created_at": 1798096496.5,
    "finished_at": null,
    "player_id": null,
    "site": "chesscom",
    "username": "sample_player"
  },
  "already_running": false,
  "engine_job": null
}
```

### `POST /api/players/<id>/update`

Look for new games. Takes `max_games`, `time_class` and `thoroughness`, answers like the
above, without `engine_job`. Known games are not analysed again.

### `DELETE /api/players/<id>`

Deletes the player with all games and practice, and stops their jobs. `{"removed": true}`

## Jobs

### `GET /api/jobs`, `GET /api/jobs/<id>`

`{"jobs": [...]}`, newest first: what is waiting or running, or with `?all=1` also recent
finished ones. One job:

```json
{
  "job": {
    "id": "f60712210a0e",
    "kind": "analysis",
    "status": "running",
    "phase": "analyzing",
    "done": 2,
    "total": 4,
    "label": "2026-01-03 against opponent",
    "seconds_left": 11,
    "cancelling": false,
    "error": null,
    "result": null,
    "created_at": 1798096496.5,
    "finished_at": null,
    "player_id": 1,
    "site": "chesscom",
    "username": "sample_player"
  }
}
```

* `kind`: `analysis`, `import` (older analyses), `engine`, `puzzles`.
* `status`: `queued`, `running`, `done`, `failed` (`error` says why), `cancelled`.
* `phase` while running: `fetching`, `analyzing`, `repeats` (opening habits; practice can
  start), `downloading`. `total` is 0 while it is not known. For downloads, show
  `done / total` as a percentage.
* `seconds_left` is an estimate, null until three games are finished. It never goes up.
* `player_id` is null until the games have been found, and again if the job ended before a new
  player had any finished game: such a player is not kept.

Analyses run one after the other. Every game is saved as soon as it is finished.

```json
{
  "job": {
    "id": "f60712210a0e",
    "kind": "analysis",
    "status": "done",
    "phase": "done",
    "done": 0,
    "total": 0,
    "label": "",
    "seconds_left": null,
    "cancelling": false,
    "error": null,
    "result": {
      "new_games": 4,
      "already_known": 0,
      "failed_games": 0,
      "variants_left_out": 0,
      "big_moments": 11,
      "repeats": 0
    },
    "created_at": 1798096496.5,
    "finished_at": 1798096515.7,
    "player_id": 1,
    "site": "chesscom",
    "username": "sample_player"
  }
}
```

`already_known` and `new_games` can both be used to say "nothing new", but only if
`failed_games` is 0: those could not be checked and are tried again next time. When the engine
keeps crashing the job fails. `repeats` is null when opening habits were not searched for.

### `POST /api/jobs/<id>/cancel`

Stops after the current game (`cancelling` is true until then). Finished games stay.
Answers with the job.

## Practice

### `GET /api/players/<id>/today`

Today's positions still to do, in order. Stable for the day, so a reload continues.
`?category=hung_piece` gives a list for one weakness, `?size=` (1 to 50, default 10) its
length. `state` is `new`, `due`, or `again` (missed earlier, back at the end of the list).
When `cards` is empty the list is finished: `summary` has the numbers for "8 of 10".

```json
{
  "category": null,
  "cards": [
    {"id": 1, "source": "own", "state": "new", "side": "black", "moves_asked": 1},
    {"id": 4, "source": "own", "state": "new", "side": "white", "moves_asked": 2},
    {"id": 3, "source": "own", "state": "new", "side": "black", "moves_asked": 1},
    ...
  ],
  "summary": {"total": 10, "done": 0, "remaining": 10}
}
```

Ask again after each finished card: solved ones drop out and missed ones come back.

### `POST /api/players/<id>/today/more`

Adds another `size` positions and answers like the above. Takes `size` and `category`.

### `GET /api/players/<id>/cards/<card id>`

Show a position. Start **every** card with this call: it opens a new try. Add `?again=1` when
the list says `again`. A reload continues the same try, so hints and misses are not forgotten.
Only to draw a picture of it, use `?preview=1`: `{"id": 1, "fen": "...", "side": "black"}`, and
no try is opened.
For a later move of the same position use `?step=1`; a step not reached yet is an error.
`moves_asked` is how many moves the player has to find. `context` for a Lichess puzzle is
`{"source": "lichess", "seen_before": false, "rating": 812}`; for a repeated opening mistake
(`"repeat"`) it also has `times_reached`. `last_move` is the opponent's move that led to the
position, to mark on the board, or `""` when there is none.

```json
{
  "id": 1,
  "fen": "r3k1nr/pp2pp1p/6p1/3q1b2/P2b2P1/5P2/1PP1B2P/RNBQK2R b KQkq - 0 10",
  "side": "black",
  "legal": ["a7a5", "a7a6", "a8b8", ...],
  "step": 0,
  "moves_asked": 1,
  "check": false,
  "context": {
    "source": "own",
    "seen_before": false,
    "move_number": 10,
    "date": "2026-01-04",
    "opponent": "opponent",
    "time_class": "rapid",
    "last_move": "f2f3"
  }
}
```

### `POST /api/players/<id>/cards/<card id>/answer`

Send `{"move": "f5e6", "step": 0}`; `move` can also be typed (`Be6`). The first miss of a try
is what counts, so the player may try again as often as they like. An illegal move is an
error and does not count.

Wrong: `refutation` is what the opponent would do (or null), `your_fen` the board after the
player's move, `fen` the position to go back to.

```json
{
  "correct": false,
  "done": false,
  "verdict": "This lets White win your bishop on d4 for a pawn.",
  "your_san": "Bc8",
  "your_uci": "f5c8",
  "reply": null,
  "next_step": null,
  "fen": "r3k1nr/pp2pp1p/6p1/3q1b2/P2b2P1/5P2/1PP1B2P/RNBQK2R b KQkq - 0 10",
  "legal": ["a7a5", "a7a6", "a8b8", ...],
  "refutation": {
    "san": "c3",
    "uci": "c2c3",
    "fen": "r1b1k1nr/pp2pp1p/6p1/3q4/P2b2P1/2P2P2/1P2B2P/RNBQK2R b KQkq - 0 11"
  },
  "recorded": true,
  "your_fen": "r1b1k1nr/pp2pp1p/6p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11"
}
```

Right, with more to find (`done` is false): play `reply`, then send the next move with
`step: next_step`. `fen` and `legal` are for that next move.

```json
{
  "correct": true,
  "done": false,
  "verdict": "The best move.",
  "your_san": "Bg5",
  "your_uci": "d2g5",
  "reply": {
    "uci": "f6g5",
    "san": "Qxg5",
    "fen": "r3kbnr/1ppb1p1p/p1npp1pP/6q1/3PP3/P1NQ1N2/1PP2PP1/R3KB1R w KQkq - 0 13"
  },
  "next_step": 1,
  "fen": "r3kbnr/1ppb1p1p/p1npp1pP/6q1/3PP3/P1NQ1N2/1PP2PP1/R3KB1R w KQkq - 0 13",
  "legal": ["a1a2", "a1b1", "a1c1", ...],
  "refutation": null,
  "recorded": false,
  "your_fen": "r3kbnr/1ppb1p1p/p1nppqpP/6B1/3PP3/P1NQ1N2/1PP2PP1/R3KB1R b KQkq - 2 12",
  "side": "white"
}
```

Right and finished: `clean` is true if it counted as solved, `line` starts at `start_fen`.
`played_san` and `finding_id` are only there for a position from the player's own game.

```json
{
  "correct": true,
  "done": true,
  "verdict": "The best move.",
  "your_san": "Be6",
  "your_uci": "f5e6",
  "reply": null,
  "next_step": null,
  "fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11",
  "legal": [],
  "refutation": null,
  "recorded": false,
  "your_fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11",
  "clean": false,
  "best_san": "Be6",
  "best_uci": "f5e6",
  "start_fen": "r3k1nr/pp2pp1p/6p1/3q1b2/P2b2P1/5P2/1PP1B2P/RNBQK2R b KQkq - 0 10",
  "line": [
    {
      "san": "Be6",
      "uci": "f5e6",
      "fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11"
    },
    {
      "san": "c3",
      "uci": "c2c3",
      "fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/2P2P2/1P2B2P/RNBQK2R b KQkq - 0 11"
    },
    ...
  ],
  "note": "After Bc8, White plays c3 and wins your bishop on d4 for a pawn next: c3 Bxg4 cxd4. Better was Be6.",
  "habit": "What is attacked right now, and is it protected?",
  "url": "",
  "category": "hung_piece",
  "category_label": "Left a piece hanging",
  "played_san": "Bc8",
  "finding_id": 3
}
```

### `POST /api/players/<id>/cards/<card id>/hint`

Send `{"step": 0}`. Counts as a miss. `theme` can be `""`.

```json
{
  "square": "f5",
  "piece": "bishop",
  "text": "Look at your bishop on f5.",
  "theme": "Left a piece hanging",
  "recorded": false
}
```

### `POST /api/players/<id>/cards/<card id>/reveal`

Show the answer. Counts as a miss unless the position was solved already.

```json
{
  "done": true,
  "correct": false,
  "recorded": true,
  "best_san": "Nxg5",
  "best_uci": "f3g5",
  "start_fen": "r3kbnr/1ppb1p1p/p1nppqpP/8/3PP3/P1NQ1N2/1PPB1PP1/R3KB1R w KQkq - 1 12",
  "line": [
    {
      "san": "Bg5",
      "uci": "d2g5",
      "fen": "r3kbnr/1ppb1p1p/p1nppqpP/6B1/3PP3/P1NQ1N2/1PP2PP1/R3KB1R b KQkq - 2 12"
    },
    {
      "san": "Qxg5",
      "uci": "f6g5",
      "fen": "r3kbnr/1ppb1p1p/p1npp1pP/6q1/3PP3/P1NQ1N2/1PP2PP1/R3KB1R w KQkq - 0 13"
    },
    ...
  ],
  "note": "There was a chance to win the queen on f6 for a rook and a pawn: Bg5 Qxg5 Nxg5.",
  "habit": "Checks, captures, threats, then everything else.",
  "url": "",
  "category": "missed_tactic",
  "category_label": "Missed a winning tactic",
  "played_san": "Be3",
  "finding_id": 24
}
```

To skip a position, simply go on to the next one: nothing is recorded and it stays on the list.

## Weaknesses

### `GET /api/players/<id>/weaknesses`

Biggest first; "Quiet mistakes" always last. `count` times in `games_affected` of `games`
games. `share` is the part (0 to 1) of all lost winning chances. `progress` counts practice
positions: all, seen, mastered, due. `examples` are the five worst; `card_id` is null if there
is no practice position for it yet. To practise: `/p/<id>/practice?category=<category>`.

```json
{
  "games": 4,
  "weaknesses": [
    {
      "category": "hung_piece",
      "label": "Left a piece hanging",
      "count": 4,
      "games_affected": 2,
      "share": 0.504,
      "phases": {"middlegame": 3, "opening": 1},
      "concept": {
        "what": "Your opponent could win one of your pieces and get too little back.",
        "why": "Either the piece you moved landed on an attacked square, or you missed a threat to a piece somewhere else on the board.",
        "fix": "After your opponent moves, ask what that move attacks. Before you let go of your own piece, check that every piece you own is protected or out of reach.",
        "habit": "What is attacked right now, and is it protected?"
      },
      "progress": {"total": 2, "seen": 1, "mastered": 0, "due": 0, "attempts": 1, "correct": 0},
      "examples": [
        {
          "id": 18,
          "game_id": 3,
          "ply": 22,
          "move_number": 11,
          "kind": "blunder",
          "category": "hung_piece",
          "category_label": "Left a piece hanging",
          "phase": "middlegame",
          "fen": "rn2k2r/ppq1ppb1/3pbnpp/2p5/3PP3/P4P2/1PPBN1PP/RN1QKB1R b KQkq - 0 11",
          "study_worthy": true,
          "card_id": 3,
          "opponent": "opponent",
          "date": "2026-01-02",
          "side": "black",
          "played": {"san": "Bd5", "uci": "e6d5"},
          "verdict": "You were about even, now you are losing.",
          "win_before": 57.67,
          "win_after": 22.05,
          "seconds_spent": null,
          "clock_left": null
        },
        ...
      ]
    },
    ...
  ]
}
```

### `GET /api/players/<id>/weaknesses/<category>`

The same for one, as `{"games": 4, "weakness": {...}}`, with all its examples.

## Games

### `GET /api/players/<id>/games`

Newest first. Filters: `result` (`win`, `loss`, `draw`, `unknown`), `time_class`, `side`,
`search` (opponent or opening), `limit` (default 50, up to 200), `offset`. `total` counts all
games that match.

```json
{
  "total": 2,
  "games": [
    {
      "id": 1,
      "url": "",
      "time_class": "rapid",
      "white": "opponent",
      "black": "sample_player",
      "opponent": "opponent",
      "result": "loss",
      "termination": "",
      "user_rating": 710,
      "opponent_rating": 700,
      "opening": "",
      "eco": "",
      "blunders": 1,
      "mistakes": 1,
      "inaccuracies": 5,
      "big_moments": 2,
      "date": "2026-01-04",
      "side": "black",
      "let_slip_ply": null,
      "could_not_analyse": false
    },
    ...
  ]
}
```

`big_moments` are the mistakes worth studying. `let_slip_ply` is the half-move where a clearly
winning position was reached in a game that was not won.

### `GET /api/players/<id>/games/<game id>`

One game with all its moves. Winning chances are only known at flagged moves; everywhere else
they are null, which does not mean the move was good or bad. `playout_id` is set when there is
a winning position to play on from. `clock` is seconds left, if the site gave it.

```json
{
  "game": {
    "id": 1,
    "url": "",
    "time_class": "rapid",
    "white": "opponent",
    "black": "sample_player",
    "opponent": "opponent",
    "result": "loss",
    "termination": "",
    "user_rating": 710,
    "opponent_rating": 700,
    "opening": "",
    "eco": "",
    "blunders": 1,
    "mistakes": 1,
    "inaccuracies": 5,
    "big_moments": 2,
    "date": "2026-01-04",
    "side": "black",
    "let_slip_ply": null,
    "could_not_analyse": false,
    "playout_id": null
  },
  "start_fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
  "moves": [
    {
      "ply": 1,
      "move_number": 1,
      "side": "white",
      "yours": false,
      "san": "Nf3",
      "uci": "g1f3",
      "fen": "rnbqkbnr/pppppppp/8/8/8/5N2/PPPPPPPP/RNBQKB1R b KQkq - 1 1",
      "clock": null,
      "finding_id": null,
      "kind": null,
      "win_before": null,
      "win_after": null
    },
    {
      "ply": 2,
      "move_number": 1,
      "side": "black",
      "yours": true,
      "san": "g6",
      "uci": "g7g6",
      "fen": "rnbqkbnr/pppppp1p/6p1/8/8/5N2/PPPPPPPP/RNBQKB1R w KQkq - 0 2",
      "clock": null,
      "finding_id": null,
      "kind": null,
      "win_before": null,
      "win_after": null
    },
    ...
  ],
  "findings": [
    {
      "id": 1,
      "game_id": 1,
      "ply": 10,
      "move_number": 5,
      "kind": "inaccuracy",
      "category": "dropped_pawn",
      "category_label": "Lost a pawn",
      "phase": "opening",
      "fen": "rnbqk1nr/pp2ppbp/2p3p1/3P4/P2P4/5N2/1PP2PPP/RNBQKB1R b KQkq - 0 5",
      "study_worthy": false,
      "card_id": null,
      "opponent": "opponent",
      "date": "2026-01-04",
      "side": "black",
      "played": {"san": "Bf5", "uci": "c8f5"},
      "verdict": "You were about even, now you are worse.",
      "win_before": 46.14,
      "win_after": 36.45,
      "seconds_spent": null,
      "clock_left": null
    },
    ...
  ]
}
```

With `?answers=1` every entry in `findings` has the full form below.

### `GET /api/players/<id>/findings/<finding id>`

One mistake with its explanation. `played_line` is what happened or could have happened,
`best_line` the better way; both start at `fen`. `engine_details` is for an expander, not for
the main text.

```json
{
  "finding": {
    "id": 3,
    "game_id": 1,
    "ply": 20,
    "move_number": 10,
    "kind": "blunder",
    "category": "hung_piece",
    "category_label": "Left a piece hanging",
    "phase": "opening",
    "fen": "r3k1nr/pp2pp1p/6p1/3q1b2/P2b2P1/5P2/1PP1B2P/RNBQK2R b KQkq - 0 10",
    "study_worthy": true,
    "card_id": 1,
    "opponent": "opponent",
    "date": "2026-01-04",
    "side": "black",
    "played": {"san": "Bc8", "uci": "f5c8"},
    "verdict": "You were about even, now you are losing.",
    "win_before": 49.82,
    "win_after": 16.37,
    "seconds_spent": null,
    "clock_left": null,
    "best": {"san": "Be6", "uci": "f5e6"},
    "note": "After Bc8, White plays c3 and wins your bishop on d4 for a pawn next: c3 Bxg4 cxd4. Better was Be6.",
    "habit": "What is attacked right now, and is it protected?",
    "played_line": [
      {
        "san": "Bc8",
        "uci": "f5c8",
        "fen": "r1b1k1nr/pp2pp1p/6p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11"
      },
      {
        "san": "c3",
        "uci": "c2c3",
        "fen": "r1b1k1nr/pp2pp1p/6p1/3q4/P2b2P1/2P2P2/1P2B2P/RNBQK2R b KQkq - 0 11"
      },
      ...
    ],
    "best_line": [
      {
        "san": "Be6",
        "uci": "f5e6",
        "fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/5P2/1PP1B2P/RNBQK2R w KQkq - 1 11"
      },
      {
        "san": "c3",
        "uci": "c2c3",
        "fen": "r3k1nr/pp2pp1p/4b1p1/3q4/P2b2P1/2P2P2/1P2B2P/RNBQK2R b KQkq - 0 11"
      },
      ...
    ],
    "engine_details": {"eval_before": "-0.02", "eval_after": "-4.43"},
    "url": ""
  }
}
```

### `POST /api/players/<id>/findings/<finding id>/card`

"Try it": the practice card for this mistake, made now if there is none. Go on with
`GET .../cards/<card id>`. Only for `study_worthy` mistakes, otherwise `too_small`.

```json
{"card_id": 16}
```

### `POST /api/players/<id>/findings/<finding id>/ai-note`

The note in other words. Can take up to 45 seconds, so show `note` first and replace it when
this arrives. `source` is `ai`, or `template` when there is no AI (then it equals `note`).

```json
{
  "text": "After Bc8, White plays c3 and wins your bishop on d4 for a pawn next: c3 Bxg4 cxd4. Better was Be6.",
  "source": "template"
}
```

## Progress

### `GET /api/players/<id>/progress`

`trend` has groups of ten games (`?bucket=`), oldest first; only the oldest can be smaller.
`?time_class=` narrows the trend. `winning_positions` compares games won with games where a
win was let slip, so describe it as games, not positions. `attempts` and the other practice
numbers count first tries, one per position and day. `cards` leaves out Lichess puzzles that
were never shown. `by_phase` has counts, not rates.

```json
{
  "stats": {
    "games": 4,
    "games_failed": 0,
    "moves": 154,
    "avg_win_loss": 2.984,
    "wins": 1,
    "draws": 0,
    "losses": 2,
    "findings": {"inaccuracy": 16, "mistake": 5, "blunder": 6},
    "by_phase": {
      "middlegame": {"mistakes": 9, "win_loss": 182.8, "games_affected": 4},
      "opening": {"mistakes": 2, "win_loss": 44.8, "games_affected": 2}
    },
    "winning_positions": {"games": 1, "won": 1, "let_slip": 0, "rate": 1.0},
    "cards": {"total": 16, "seen": 2, "due": 0, "mastered": 0},
    "attempts": 2,
    "attempts_correct": 0,
    "attempts_today": 2,
    "correct_today": 0,
    "practice_days": 1,
    "streak_days": 1
  },
  "trend": [
    {
      "from_date": "2026-01-01",
      "to_date": "2026-01-04",
      "games": 4,
      "moves": 154,
      "mistakes": 11,
      "mistakes_per_100": 7.14,
      "avg_win_loss": 2.984,
      "wins": 1,
      "draws": 0,
      "losses": 2,
      "win_rate": 0.3333,
      "last_rating": 710,
      "categories": {"hung_piece": 4, "dropped_pawn": 1, "positional_other": 4, "missed_tactic": 2}
    }
  ]
}
```

### `GET /api/players/<id>/repeats`

Opening mistakes made in at least two games, costliest first. Practise with `card_id` (only
the top five have one). They are searched for in up to 100 recent games, so `times_reached` can be
more than the number of games in the library. `win_loss` is the cost in points of winning chances.

```json
{
  "repeats": [
    {
      "fen": "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3",
      "side": "black",
      "move_number": 3,
      "moves_san": "1. e4 e5 2. Qh5 Nc6 3. Bc4",
      "move_uci": "g8f6",
      "move_san": "Nf6",
      "count": 2,
      "times_reached": 2,
      "win_loss": 50.3,
      "examples": [
        {"url": "https://example.com/game/6", "date": "2026-01-06", "opponent": "opponent"},
        ...
      ],
      "id": 1,
      "rank": 1,
      "card_id": 17
    }
  ]
}
```

### `GET /api/players/<id>/repeats/<repeat id>`

The same with the better move:

```json
{
  "repeat": {
    "fen": "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3",
    "side": "black",
    "move_number": 3,
    "moves_san": "1. e4 e5 2. Qh5 Nc6 3. Bc4",
    "move_uci": "g8f6",
    "move_san": "Nf6",
    "count": 2,
    "times_reached": 2,
    "win_loss": 50.3,
    "examples": [
      {"url": "https://example.com/game/6", "date": "2026-01-06", "opponent": "opponent"},
      ...
    ],
    "id": 1,
    "rank": 1,
    "card_id": 17,
    "best": {"san": "g6", "uci": "g7g6"},
    "best_line": [
      {
        "san": "g6",
        "uci": "g7g6",
        "fen": "r1bqkbnr/pppp1p1p/2n3p1/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 0 4"
      },
      {
        "san": "Qd1",
        "uci": "h5d1",
        "fen": "r1bqkbnr/pppp1p1p/2n3p1/4p3/2B1P3/8/PPPP1PPP/RNBQK1NR b KQkq - 1 4"
      },
      ...
    ]
  }
}
```

## Winning positions to play again

### `GET /api/players/<id>/playouts`

Games in which the player was clearly winning and did not win. `status` is `new`, `playing`,
`won`, `drawn`, `lost` or `given_up` (for the latest try), with `tries` and `wins` in total.

```json
{
  "playouts": [
    {
      "id": 1,
      "game_id": 5,
      "fen": "rnbqkbnr/ppp1pppp/8/3p4/4P1Q1/8/PPPP1PPP/RNB1KBNR b KQkq - 1 2",
      "ply": 4,
      "status": "new",
      "tries": 0,
      "wins": 0,
      "last_ts": null,
      "opponent": "opponent",
      "time_class": "rapid",
      "game_result": "loss",
      "url": "https://example.com/game/7",
      "date": "2026-01-07",
      "side": "black"
    }
  ]
}
```

### `GET /api/players/<id>/playouts/<playout id>`

The current state, for a reload.

```json
{
  "playout": {
    "id": 1,
    "game_id": 5,
    "ply": 4,
    "status": "playing",
    "tries": 1,
    "wins": 0,
    "last_ts": 1798096518.5193367,
    "opponent": "opponent",
    "time_class": "rapid",
    "game_result": "loss",
    "url": "https://example.com/game/7",
    "start_fen": "rnbqkbnr/ppp1pppp/8/3p4/4P1Q1/8/PPPP1PPP/RNB1KBNR b KQkq - 1 2",
    "fen": "rn1qkbnr/ppp1pppp/8/3p4/4P1b1/7P/PPPP1PP1/RNB1KBNR b KQkq - 0 3",
    "side": "black",
    "legal": ["a7a5", "a7a6", "b7b5", ...],
    "history": ["c8g4", "h2h3"],
    "finished": false,
    "moves_played": 1,
    "can_take_back": true,
    "date": "2026-01-07",
    "take_back": {
      "fen": "rnbqkbnr/ppp1pppp/8/3p4/4P1Q1/8/PPPP1PPP/RNB1KBNR b KQkq - 1 2",
      "legal": ["a7a5", "a7a6", "b7b5", ...],
      "history": [],
      "moves_played": 0
    }
  }
}
```

### `POST /api/players/<id>/playouts/<playout id>/start`, `POST /api/players/<id>/playouts/<playout id>/give-up`

Begin a new try from `start_fen`, or end this one. Both answer like the above.

### `POST /api/players/<id>/playouts/<playout id>/move`

Send `{"move": "c8g4", "history": []}`: `history` is every move since `start_fen` as the
server last gave it. Leaving out the last pair of moves takes them back, once per try while
`can_take_back` is true; `take_back` is the board to show then, or null. The try is won by winning the game or by still being far ahead after
ten moves. `result` is null until it is finished. `message` can be `""`.

```json
{
  "fen": "rn1qkbnr/ppp1pppp/8/3p4/4P1b1/7P/PPPP1PP1/RNB1KBNR b KQkq - 0 3",
  "side": "black",
  "legal": ["a7a5", "a7a6", "b7b5", ...],
  "history": ["c8g4", "h2h3"],
  "status": "playing",
  "finished": false,
  "moves_played": 1,
  "can_take_back": true,
  "id": 1,
  "your_san": "Bxg4",
  "your_uci": "c8g4",
  "reply": {
    "uci": "h2h3",
    "san": "h3",
    "fen": "rn1qkbnr/ppp1pppp/8/3p4/4P1b1/7P/PPPP1PP1/RNB1KBNR b KQkq - 0 3"
  },
  "win_chance": 94.1,
  "drop": 0.0,
  "big_drop": false,
  "result": null,
  "held": false,
  "message": "",
  "take_back": {
    "fen": "rnbqkbnr/ppp1pppp/8/3p4/4P1Q1/8/PPPP1PPP/RNB1KBNR b KQkq - 1 2",
    "legal": ["a7a5", "a7a6", "b7b5", ...],
    "history": [],
    "moves_played": 0
  }
}
```

## Analyses from version 1

### `GET /api/old-runs`

Older `analysis` folders next to the program or in the folder it was started from.
`new_games` counts the games that are not in the library yet; offer only runs where it is
above 0.

```json
{
  "runs": [
    {
      "id": "sample_player_20260105_120000",
      "username": "sample_player",
      "date": "2026-01-05",
      "games": 4,
      "new_games": 0
    }
  ]
}
```

### `POST /api/old-runs/import`

Send `{"ids": [...]}`, optionally with `thoroughness`. Analyses the games again, one job of
kind `import` per player: 202 with `{"jobs": [...]}`.
