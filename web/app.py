"""The Flask app: pages, error pages and the checks every request goes through."""

from __future__ import annotations

import ipaddress
import socket
from typing import Optional
from urllib.parse import urlsplit

from flask import Flask, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from blab.errors import UserFacingError
from blab.library import Library
from blab.models import CATEGORIES, CATEGORY_LABELS

from .api import ApiError, make_api, player_json
from .jobs import Runner

MAX_UPLOAD = 20 * 1024 * 1024
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
ANY_ADDRESS = {"0.0.0.0", "::"}
TABS = ("today", "practice", "weaknesses", "games", "progress")
# Styles may be inline because the chessboard library sets style attributes on its pieces.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def create_app(
    lib: Optional[Library] = None, runner: Optional[Runner] = None, host: str = "127.0.0.1"
) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD + 64 * 1024  # the form around the file
    app.json.sort_keys = False
    lib = lib or Library()
    runner = runner or Runner(lib)
    app.extensions["blunder_lab"] = {"library": lib, "runner": runner}
    _add_safety(app, host)
    _add_errors(app)
    app.register_blueprint(make_api(lib, runner))
    _add_pages(app, lib)
    return app


# ---------- who may talk to us ----------


def host_allowed(header: str, bound_to: str) -> bool:
    """Only our own names, so that a web page cannot reach us through a domain of its own.

    When listening on every address, any plain IP address and this computer's own name are
    fine too: that attack needs a domain name.
    """
    try:
        name = (urlsplit(f"//{header}").hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if name in LOCAL_NAMES or name == bound_to.strip("[]").lower():
        return True
    if bound_to not in ANY_ADDRESS:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        own = socket.gethostname().lower()
        return bool(name) and name in {own, own.partition(".")[0], own.partition(".")[0] + ".local"}


def _add_safety(app: Flask, bound_to: str) -> None:
    @app.before_request
    def check():
        if not host_allowed(request.host, bound_to):
            return _refuse("This address is not one Blunder Lab answers to.")
        origin = request.headers.get("Origin")
        site = request.headers.get("Sec-Fetch-Site")
        ours = origin is not None and urlsplit(origin).netloc.lower() == request.host.lower()
        if request.path.startswith("/api/") and site in ("cross-site", "same-site"):
            return _refuse("Requests from other websites are not allowed.")
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        if origin is not None and not ours:
            return _refuse("Requests from other websites are not allowed.")
        # Another site cannot send JSON here without asking first, which we never answer.
        # It could send a form, so a form has to prove that it comes from our own page.
        if request.is_json or ours or site == "same-origin":
            return None
        return _refuse("Send this request as JSON.")

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response


def _refuse(message: str):
    return jsonify(error=message, code="refused"), 403


# ---------- errors ----------


def _add_errors(app: Flask) -> None:
    def answer(message: str, code: str, status: int):
        if request.path.startswith("/api/"):
            return jsonify(error=message, code=code), status
        return render_template("error.html", message=message), status

    @app.errorhandler(UserFacingError)
    def expected(error: UserFacingError):
        if isinstance(error, ApiError):
            return answer(str(error), error.code, error.status)
        return answer(str(error), "not_possible", 400)

    @app.errorhandler(HTTPException)
    def http(error: HTTPException):
        status = error.code or 500
        messages = {
            404: "There is nothing here.",
            405: "That cannot be done here.",
            413: "That file is too big. The limit is 20 MB.",
        }
        codes = {404: "not_found", 413: "too_big"}
        message = messages.get(status, "That request could not be read.")
        return answer(message, codes.get(status, "bad_request"), status)

    @app.errorhandler(Exception)
    def unexpected(error: Exception):
        app.logger.exception("Unexpected error in %s", request.path)
        message = "Something went wrong. The details are in the window Blunder Lab was started from."
        return answer(message, "bug", 500)


# ---------- pages ----------


def _add_pages(app: Flask, lib: Library) -> None:
    def page(template: str, pid: int, **values):
        player = lib.get_player(pid)
        if player is None:
            raise ApiError("That player is not in your library.", "not_found", 404)
        return render_template(template, player=player_json(player, lib), **values)

    @app.context_processor
    def everywhere() -> dict:
        return {"players": [player_json(p, lib) for p in lib.players()], "player": None}

    @app.get("/")
    def home():
        players = lib.players()
        if not players:
            return redirect(url_for("setup"))
        return redirect(url_for("tab", pid=players[0]["id"], name="today"))

    @app.get("/setup")
    def setup():
        return render_template("setup.html")

    @app.get("/settings")
    def settings():
        return render_template("settings.html")

    @app.get("/p/<int:pid>")
    def player_home(pid: int):
        return redirect(url_for("tab", pid=pid, name="today"))

    @app.get(f"/p/<int:pid>/<any({', '.join(TABS)}):name>")
    def tab(pid: int, name: str):
        # Practice of one weakness: /p/1/practice?category=hung_piece
        category = request.args.get("category")
        category = category if category in CATEGORIES else None
        return page(
            f"{name}.html", pid, page=name, category=category,
            category_label=CATEGORY_LABELS.get(category or ""),
        )

    @app.get("/p/<int:pid>/games/<int:gid>")
    def game(pid: int, gid: int):
        row = lib.game(gid)
        if row is None or row["player_id"] != pid:
            raise ApiError("That game is not in your library.", "not_found", 404)
        return page("game.html", pid, page="games", game_id=gid)

    @app.get("/p/<int:pid>/playouts/<int:oid>")
    def playout(pid: int, oid: int):
        row = lib.playout(oid)
        if row is None or row["player_id"] != pid:
            raise ApiError("That position is not in your library.", "not_found", 404)
        return page("playout.html", pid, page="games", playout_id=oid)
