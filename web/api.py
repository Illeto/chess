"""The JSON API. ``docs/api.md`` shows every endpoint with a real answer.

Two rules hold throughout. Everything under ``/players/<id>`` belongs to that player, or it
is a 404. And the right move for a position is only sent once the player has moved there or
asked for it; lists that merely mention a mistake leave it out.
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

import chess
import chess.pgn
from flask import Blueprint, abort, jsonify, request

from blab import (
    __version__,
    aiwriter,
    lessons,
    notes,
    pipeline,
    profile,
    puzzledb,
    sources,
    training,
)
from blab.errors import UserFacingError
from blab.library import Library
from blab.models import CATEGORIES

from . import engine_pool
from .jobs import THOROUGHNESS, Job, Runner

MAX_GAMES = 500
EXAMPLES = 5  # mistakes shown with a weakness
GRADE_LIMIT = engine_pool.in_time(training.DEFAULT_LIMIT)
PLAYOUT_LIMIT = engine_pool.in_time(training.PLAYOUT_LIMIT)


class ApiError(UserFacingError):
    """A plain message plus a word the page's script can act on."""

    def __init__(self, message: str, code: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


# ---------- reading requests ----------


def _body() -> Dict[str, Any]:
    if request.mimetype == "multipart/form-data":
        return request.form.to_dict()
    data = request.get_json(silent=True)
    if data is None and request.get_data(cache=True).strip():
        raise ApiError("That request could not be read.", "bad_request")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ApiError("That request could not be read.", "bad_request")
    return data


def _whole(value: Any, name: str, default: int, low: int, high: int) -> int:
    if value in (None, ""):
        return default
    try:
        if isinstance(value, bool) or int(value) != float(value):
            raise ValueError
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ApiError(f"{name} must be a whole number.", "bad_request") from None
    if not low <= number <= high:
        raise ApiError(f"{name} must be between {low} and {high}.", "bad_request")
    return number


def _choice(value: Any, name: str, allowed, default: Optional[str] = None) -> Optional[str]:
    if value in (None, ""):
        return default
    if value not in allowed:
        raise ApiError(f"{name} must be one of: {', '.join(allowed)}.", "bad_request")
    return value


def _flag(value: Any) -> bool:
    return value is True or str(value).lower() in ("1", "true", "yes", "on")


def _analysis_options(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "max_games": _whole(
            data.get("max_games"), "Number of games", pipeline.DEFAULT_GAMES, 1, MAX_GAMES
        ),
        "time_class": _choice(data.get("time_class"), "Time control", sources.TIME_CLASSES),
        "thoroughness": _choice(
            data.get("thoroughness"), "Thoroughness", tuple(THOROUGHNESS), "normal"
        ),
    }


def _uploaded_pgn() -> Optional[str]:
    upload = request.files.get("pgn")
    if upload is None or not upload.filename:
        return None
    text = sources.decode_pgn(upload.read())
    if not text.strip():
        raise ApiError("That PGN file is empty.", "bad_request")
    return text


# ---------- shaping answers ----------


def web_safe(value: Any) -> Any:
    """Blank every ``url`` that is not a web address: a PGN can put a script in there."""
    if isinstance(value, dict):
        return {
            k: (v if str(v or "").startswith(("https://", "http://")) else "")
            if k == "url"
            else web_safe(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [web_safe(item) for item in value]
    return value


def send(payload: Any, status: int = 200):
    return jsonify(web_safe(payload)), status


def _pick(row: dict, *names: str) -> dict:
    return {name: row[name] for name in names}


def player_json(player: dict, lib: Library) -> dict:
    """A player as pages and scripts see them, with totals when they come from a list."""
    out = _pick(player, "id", "site", "username", "display")
    out["site_name"] = sources.SITE_NAMES[player["site"]]
    out["can_update"] = player["site"] != "pgn"
    row = player if "games" in player else next(
        (p for p in lib.players() if p["id"] == player["id"]), player
    )
    out.update(games=row.get("games", 0), due=row.get("due", 0))
    out["last_checked_at"] = row.get("checked_at") or row.get("last_analyzed_at")
    return out


def status_json(lib: Library, runner: Runner) -> dict:
    installing = runner.list(kind="engine")
    downloading = runner.list(kind="puzzles")
    return {
        "version": __version__,
        "engine": {
            "ready": engine_pool.ready(),
            "installing": bool(installing),
            "job_id": installing[0].id if installing else None,
        },
        "puzzles": {
            **puzzledb.status(),
            "downloading": bool(downloading),
            "job_id": downloading[0].id if downloading else None,
        },
        "ai_notes": aiwriter.available(),
        "players": [player_json(p, lib) for p in lib.players()],
        "jobs": [job.public() for job in runner.list()],
    }


def finding_summary(row: dict) -> dict:
    """A mistake without its solution."""
    return {
        **_pick(
            row, "id", "game_id", "ply", "move_number", "kind", "category", "category_label",
            "phase", "fen", "study_worthy", "card_id", "opponent",
        ),
        "date": row["game_date"],
        "side": row["user_color"].lower(),
        "played": {"san": row["your_move_san"], "uci": row["your_move_uci"]},
        "verdict": notes.verdict(row),
        "win_before": row["win_before"],
        "win_after": row["win_after"],
        "seconds_spent": row["seconds_spent"],
        "clock_left": row["clock_left"],
    }


def finding_full(row: dict) -> dict:
    played = f"{row['your_move_uci']} {row['reply_uci']}"
    return {
        **finding_summary(row),
        "best": {"san": row["best_move_san"], "uci": row["best_move_uci"]},
        "note": notes.note(row),
        "habit": lessons.concept(row["category"])["habit"],
        "played_line": training.line_steps(row["fen"], played),
        "best_line": training.line_steps(row["fen"], row["pv_uci"] or row["best_move_uci"]),
        "engine_details": _pick(row, "eval_before", "eval_after"),
        "url": row["url"],
    }


def _game_json(row: dict) -> dict:
    return {
        **_pick(
            row, "id", "url", "time_class", "white", "black", "opponent", "result", "termination",
            "user_rating", "opponent_rating", "opening", "eco", "blunders", "mistakes",
            "inaccuracies",
        ),
        "big_moments": row["study_worthy"],
        "date": row["game_date"],
        "side": row["user_color"].lower(),
        "let_slip_ply": row["let_slip_ply"],
        "could_not_analyse": bool(row["error"]),
    }


def _moves_json(row: dict, findings: List[dict]) -> dict:
    """Every move with the board after it. Win chances only where the careful look was taken."""
    game = chess.pgn.read_game(io.StringIO(row["pgn"]))
    if game is None:
        return {"start_fen": chess.STARTING_FEN, "moves": []}
    flagged = {f["ply"]: f for f in findings}
    side = row["user_color"].lower()
    moves = []
    for node in game.mainline():
        board = node.parent.board()
        mover = "white" if board.turn == chess.WHITE else "black"
        ply = node.ply()
        found = flagged.get(ply) if mover == side else None
        moves.append(
            {
                "ply": ply,
                "move_number": board.fullmove_number,
                "side": mover,
                "yours": mover == side,
                "san": board.san(node.move),
                "uci": node.move.uci(),
                "fen": node.board().fen(),
                "clock": node.clock(),
                "finding_id": found["id"] if found else None,
                "kind": found["kind"] if found else None,
                "win_before": found["win_before"] if found else None,
                "win_after": found["win_after"] if found else None,
            }
        )
    return {"start_fen": game.board().fen(), "moves": moves}


REPEAT_SECRETS = {"best_uci", "best_san", "line_san", "line_uci"}
REPEAT_DETAILS = {"eval_before_cp", "eval_after_cp", "eval_before", "eval_after"}


def _repeat_json(repeat: dict) -> dict:
    out = {k: v for k, v in repeat.items() if k not in REPEAT_SECRETS | REPEAT_DETAILS}
    out["examples"] = [
        {**game, "date": game["date"].replace(".", "-")} for game in repeat["examples"]
    ]
    return out


def _playout_json(playout: dict) -> dict:
    out = {k: v for k, v in playout.items() if k not in ("eval_cp", "game_date", "user_color")}
    return {
        **out,
        "date": playout["game_date"],
        "side": playout["user_color"].lower(),
        **({"take_back": _take_back(playout["start_fen"], playout)} if "history" in playout else {}),
    }


def _take_back(start_fen: str, state: dict) -> Optional[dict]:
    """The position before the player's latest move, if they may still go back to it."""
    if not state["can_take_back"]:
        return None
    board = chess.Board(start_fen)
    history = state["history"][: (len(state["history"]) - 1) // 2 * 2]
    for uci in history:
        board.push_uci(uci)
    return {
        "fen": board.fen(),
        "legal": sorted(move.uci() for move in board.legal_moves),
        "history": history,
        "moves_played": len(history) // 2,
    }


# ---------- the endpoints ----------


def make_api(lib: Library, runner: Runner) -> Blueprint:
    api = Blueprint("api", __name__, url_prefix="/api")

    def player_or_404(pid: int) -> dict:
        player = lib.get_player(pid)
        if player is None:
            raise ApiError("That player is not in your library.", "not_found", 404)
        return player

    def owned(pid: int, row: Optional[dict], what: str) -> dict:
        player_or_404(pid)
        if row is None or row["player_id"] != pid:
            raise ApiError(f"That {what} is not in this library any more.", "not_found", 404)
        return row

    def started(job: Job, was_running: bool):
        return send({"job": job.public(), "already_running": was_running}, 200 if was_running else 202)

    def start(make) -> Any:
        before = {job.id for job in runner.list()}
        job = make()
        return started(job, job.id in before)

    def no_engine() -> ApiError:
        if engine_pool.ready():
            return ApiError("The chess engine is not answering. Try again.", "engine_stuck", 503)
        return ApiError("The chess engine is not installed yet.", "engine_missing", 409)

    def need_engine() -> None:
        if not engine_pool.ready() and not runner.list(kind="engine"):
            raise no_engine()

    # ---------- setup ----------

    @api.get("/status")
    def status():
        return send(status_json(lib, runner))

    @api.post("/engine/install")
    def install_engine():
        again = _flag(_body().get("again"))
        if engine_pool.ready() and not again:
            raise ApiError("The chess engine is installed already.", "engine_ready", 409)
        return start(lambda: runner.install_engine(again))

    @api.post("/puzzles/download")
    def download_puzzles():
        return start(runner.download_puzzles)

    # ---------- jobs ----------

    @api.get("/jobs")
    def jobs():
        active_only = not _flag(request.args.get("all"))
        return send({"jobs": [job.public() for job in runner.list(active_only)]})

    def job_or_404(job_id: str) -> Job:
        job = runner.get(job_id)
        if job is None:
            raise ApiError(
                "Blunder Lab was restarted in the meantime. Games that were finished are "
                "saved; start again to get the rest.",
                "job_gone",
                404,
            )
        return job

    @api.get("/jobs/<job_id>")
    def job(job_id: str):
        return send({"job": job_or_404(job_id).public()})

    @api.post("/jobs/<job_id>/cancel")
    def cancel_job(job_id: str):
        found = job_or_404(job_id)
        runner.cancel(found)
        return send({"job": found.public()})

    # ---------- players ----------

    @api.get("/players")
    def players():
        return send({"players": [player_json(p, lib) for p in lib.players()]})

    @api.post("/players")
    def add_player():
        data = _body()
        site = _choice(data.get("site"), "Site", tuple(sources.SITE_NAMES), "chesscom")
        username = sources.validate_username(site, data.get("username") or "")
        options = _analysis_options(data)
        pgn = _uploaded_pgn()
        if site == "pgn" and pgn is None:
            raise ApiError("Choose a PGN file with your games.", "pgn_missing")
        known = lib.find_player(site, username)
        engine_job = None
        if not engine_pool.ready():
            if not _flag(data.get("install_engine")):
                need_engine()
            if not known:
                sources.check_player(site, username, pgn)
            engine_job = runner.install_engine()
        before = {job.id for job in runner.list()}
        job = runner.analyse(
            site, username, pgn=pgn, player_id=known["id"] if known else None, **options
        )
        was_running = job.id in before
        return send(
            {
                "job": job.public(),
                "already_running": was_running,
                "engine_job": engine_job.public() if engine_job else None,
            },
            200 if was_running else 202,
        )

    @api.get("/players/<int:pid>")
    def player(pid: int):
        return send({"player": player_json(player_or_404(pid), lib)})

    @api.post("/players/<int:pid>/update")
    def update_player(pid: int):
        found = player_or_404(pid)
        options = _analysis_options(_body())
        if found["site"] == "pgn":
            raise ApiError(
                "These games came from a PGN file. Add a newer file to get more.", "pgn_missing"
            )
        need_engine()
        return start(
            lambda: runner.analyse(found["site"], found["username"], player_id=pid, **options)
        )

    @api.delete("/players/<int:pid>")
    def remove_player(pid: int):
        found = player_or_404(pid)
        runner.forget_player(found)
        lib.remove_player(pid)
        return send({"removed": True})

    # ---------- games from version 1 ----------

    @api.get("/old-runs")
    def old_runs():
        runs = pipeline.old_runs(lib)
        return send({"runs": [{k: v for k, v in run.items() if k != "path"} for run in runs]})

    @api.post("/old-runs/import")
    def import_old_runs():
        data = _body()
        wanted = data.get("ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("Choose at least one older analysis.", "bad_request")
        thoroughness = _analysis_options(data)["thoroughness"]
        runs = {run["id"]: run for run in pipeline.old_runs(lib)}
        if any(not isinstance(i, str) or i not in runs for i in wanted):
            raise ApiError("That older analysis was not found.", "not_found", 404)
        need_engine()
        by_player: Dict[str, List[dict]] = {}
        for run_id in dict.fromkeys(wanted):
            by_player.setdefault(runs[run_id]["username"].casefold(), []).append(runs[run_id])
        started_jobs = [
            runner.import_old_runs(group[0]["username"], group, thoroughness)
            for group in by_player.values()
        ]
        return send({"jobs": [job.public() for job in started_jobs]}, 202)

    # ---------- practice ----------

    def today_json(pid: int, extra: bool = False) -> dict:
        player_or_404(pid)
        data = _body() if request.method == "POST" else request.args
        category = _choice(data.get("category"), "Category", CATEGORIES)
        size = _whole(data.get("size"), "Number of positions", 10, 1, 50)
        cards = training.today(lib, pid, size, category, extra=extra)
        return {
            "category": category,
            "cards": cards,
            "summary": training.today_summary(lib, pid, category),
        }

    @api.get("/players/<int:pid>/today")
    def today(pid: int):
        return send(today_json(pid))

    @api.post("/players/<int:pid>/today/more")
    def more_today(pid: int):
        return send(today_json(pid, extra=True))

    def step_of(data) -> int:
        return _whole(data.get("step"), "Step", 0, 0, 10)

    @api.get("/players/<int:pid>/cards/<int:cid>")
    def card(pid: int, cid: int):
        row = owned(pid, lib.card(cid), "position")
        if _flag(request.args.get("preview")):
            return send(_pick(row, "id", "fen", "side"))
        again = _flag(request.args.get("again"))
        return send(training.position(lib, cid, step_of(request.args), again=again))

    @api.post("/players/<int:pid>/cards/<int:cid>/hint")
    def hint(pid: int, cid: int):
        owned(pid, lib.card(cid), "position")
        return send(training.hint(lib, cid, step_of(_body())))

    @api.post("/players/<int:pid>/cards/<int:cid>/reveal")
    def reveal(pid: int, cid: int):
        owned(pid, lib.card(cid), "position")
        return send(training.reveal(lib, cid))

    @api.post("/players/<int:pid>/cards/<int:cid>/answer")
    def answer(pid: int, cid: int):
        owned(pid, lib.card(cid), "position")
        data = _body()
        step = step_of(data)
        return send(
            engine_pool.grader.run(
                lambda engine: training.answer(
                    lib,
                    cid,
                    str(data.get("move") or ""),
                    step,
                    hinted=_flag(data.get("hinted")),
                    first_try=_flag(data.get("first_try", True)),
                    engine=engine,
                    limit=GRADE_LIMIT,
                )
            )
        )

    # ---------- weaknesses ----------

    def weakness_groups(pid: int) -> tuple:
        rows = lib.findings(pid, study_only=True)
        games = lib.stats(pid)["games"]
        progress = training.category_progress(lib, pid)
        nothing = {"total": 0, "seen": 0, "mastered": 0, "due": 0, "attempts": 0, "correct": 0}
        groups = [
            {
                **_pick(group, "category", "label", "count", "games_affected"),
                "share": round(group["share"], 3),
                "phases": dict(group["phases"]),
                "concept": _pick(
                    lessons.concept(group["category"]), "what", "why", "fix", "habit"
                ),
                "progress": progress.get(group["category"], nothing),
            }
            for group in profile.build_error_profile(rows, games=games)
        ]
        return rows, games, groups

    def examples(rows: List[dict], category: str) -> List[dict]:
        found = [r for r in rows if r["category"] == category]
        return sorted(found, key=lambda r: -r["win_loss"])

    @api.get("/players/<int:pid>/weaknesses")
    def weaknesses(pid: int):
        player_or_404(pid)
        rows, games, groups = weakness_groups(pid)
        for group in groups:
            worst = examples(rows, group["category"])[:EXAMPLES]
            group["examples"] = [finding_summary(r) for r in worst]
        return send({"games": games, "weaknesses": groups})

    @api.get("/players/<int:pid>/weaknesses/<category>")
    def weakness(pid: int, category: str):
        player_or_404(pid)
        rows, games, groups = weakness_groups(pid)
        group = next((g for g in groups if g["category"] == category), None)
        if group is None:
            raise ApiError("There are no mistakes of that kind.", "not_found", 404)
        group["examples"] = [finding_summary(r) for r in examples(rows, category)]
        return send({"games": games, "weakness": group})

    # ---------- games and mistakes ----------

    @api.get("/players/<int:pid>/games")
    def games(pid: int):
        player_or_404(pid)
        args = request.args
        side = _choice(args.get("side"), "Side", ("white", "black"))
        filters = {
            "result": _choice(args.get("result"), "Result", ("win", "loss", "draw", "unknown")),
            "time_class": _choice(args.get("time_class"), "Time control", sources.TIME_CLASSES),
            "user_color": side.capitalize() if side else None,
            "search": (args.get("search") or "").strip()[:100] or None,
        }
        limit = _whole(args.get("limit"), "Limit", 50, 1, 200)
        offset = _whole(args.get("offset"), "Offset", 0, 0, 1_000_000)
        rows = lib.games(pid, limit, offset, **filters)
        return send({"total": lib.count_games(pid, **filters), "games": [_game_json(r) for r in rows]})

    @api.get("/players/<int:pid>/games/<int:gid>")
    def game(pid: int, gid: int):
        row = owned(pid, lib.game(gid), "game")
        findings = lib.findings(pid, game_id=gid)
        shape = finding_full if _flag(request.args.get("answers")) else finding_summary
        playout = next((p["id"] for p in lib.playouts(pid) if p["game_id"] == gid), None)
        return send(
            {
                "game": {**_game_json(row), "playout_id": playout},
                **_moves_json(row, findings),
                "findings": [shape(f) for f in findings],
            }
        )

    @api.get("/players/<int:pid>/findings/<int:fid>")
    def finding(pid: int, fid: int):
        return send({"finding": finding_full(owned(pid, lib.finding(fid), "move"))})

    @api.post("/players/<int:pid>/findings/<int:fid>/card")
    def finding_card(pid: int, fid: int):
        owned(pid, lib.finding(fid), "move")
        card_id = lib.card_for_finding(fid)
        if card_id is None:
            raise ApiError(
                "This was only a small slip, so there is nothing to practise here.", "too_small"
            )
        return send({"card_id": card_id})

    @api.post("/players/<int:pid>/findings/<int:fid>/ai-note")
    def ai_note(pid: int, fid: int):
        text, source = aiwriter.coach(owned(pid, lib.finding(fid), "move"))
        return send({"text": text, "source": source})

    # ---------- progress ----------

    @api.get("/players/<int:pid>/progress")
    def progress(pid: int):
        player_or_404(pid)
        bucket = _whole(request.args.get("bucket"), "Games per step", 10, 1, 100)
        time_class = _choice(
            request.args.get("time_class"), "Time control", sources.TIME_CLASSES
        )
        return send(
            {"stats": lib.stats(pid), "trend": lib.trend(pid, bucket, time_class)}
        )

    @api.get("/players/<int:pid>/repeats")
    def repeats(pid: int):
        player_or_404(pid)
        return send({"repeats": [_repeat_json(r) for r in lib.repeats(pid)]})

    @api.get("/players/<int:pid>/repeats/<int:rid>")
    def repeat(pid: int, rid: int):
        player_or_404(pid)
        found = next((r for r in lib.repeats(pid) if r["id"] == rid), None)
        if found is None:
            raise ApiError("That opening mistake is not in the list any more.", "not_found", 404)
        return send(
            {
                "repeat": {
                    **_repeat_json(found),
                    "best": {"san": found["best_san"], "uci": found["best_uci"]},
                    "best_line": training.line_steps(found["fen"], found["line_uci"]),
                }
            }
        )

    # ---------- playing on from a winning position ----------

    @api.get("/players/<int:pid>/playouts")
    def playouts(pid: int):
        player_or_404(pid)
        return send({"playouts": [_playout_json(p) for p in training.list_playouts(lib, pid)]})

    @api.get("/players/<int:pid>/playouts/<int:oid>")
    def playout(pid: int, oid: int):
        owned(pid, lib.playout(oid), "position")
        return send({"playout": _playout_json(training.get_playout(lib, oid))})

    @api.post("/players/<int:pid>/playouts/<int:oid>/start")
    def start_playout(pid: int, oid: int):
        owned(pid, lib.playout(oid), "position")
        return send({"playout": _playout_json(training.start_playout(lib, oid))})

    @api.post("/players/<int:pid>/playouts/<int:oid>/give-up")
    def give_up_playout(pid: int, oid: int):
        owned(pid, lib.playout(oid), "position")
        return send({"playout": _playout_json(training.give_up_playout(lib, oid))})

    @api.post("/players/<int:pid>/playouts/<int:oid>/move")
    def playout_move(pid: int, oid: int):
        row = owned(pid, lib.playout(oid), "position")
        data = _body()
        history = data.get("history") or []
        if not isinstance(history, list):
            raise ApiError("That request could not be read.", "bad_request")

        def play(engine):
            if engine is None:
                raise no_engine()
            return training.playout_move(
                lib, oid, str(data.get("move") or ""), history, engine, PLAYOUT_LIMIT
            )

        state = engine_pool.opponent.run(play)
        return send({**state, "take_back": _take_back(row["fen"], state)})

    @api.route("/", defaults={"path": ""})
    @api.route("/<path:path>")
    def unknown(path: str):
        abort(404)

    return api
