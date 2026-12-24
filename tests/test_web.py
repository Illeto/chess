import io
import json
import re
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import chess
import chess.engine
import chess.pgn

from blab import analysis, engine_install, pipeline, puzzledb, sources, training
from blab.models import GameSource
from tests.test_cli import HAVE_ENGINE
from tests.test_library import (
    QUEEN_FEN,
    LibraryCase,
    make_analysis,
    make_finding,
    make_repeat,
)
from tests.test_pipeline import SAMPLE, PipelineCase

try:
    import flask  # noqa: F401
except ImportError:
    raise unittest.SkipTest("Flask (requirements-web.txt) not installed") from None

from web import api, engine_pool, jobs
from web.app import create_app, host_allowed

PLAYOUT_FEN = "4k3/pp3ppp/8/8/8/8/PP3PPP/3QK3 w - - 0 30"
SCHOLAR = "1. e4 e5 2. Qh5 Nc6 3. Bc4 a6 4. Qh4 { [%clk 0:09:30] } 4... Nf6 *"


def saved_game(key="g1", **changes):
    """A game whose move 4 is the mistake that ``make_finding`` describes."""
    game = chess.pgn.read_game(io.StringIO(SCHOLAR))
    game.headers.update({"White": "sample_player", "Black": "opponent"})
    fen = game.end().parent.parent.board().fen()
    findings = [
        make_finding(fen=fen, reply_uci="g8f6", reply_san="Nf6", url="javascript:alert(1)"),
        make_finding(fen=chess.STARTING_FEN, best="d2d4", played="e2e4", ply=1,
                     kind="inaccuracy", win_loss=6.0, puzzle_type="", solution_uci=""),
    ]
    values = {"source": GameSource(game=game, site="chesscom"), "url": "javascript:alert(1)"}
    return make_analysis(key, findings, **{**values, **changes})


class WebCase(LibraryCase):
    def setUp(self) -> None:
        super().setUp()
        self.lib.save_game(self.player, saved_game())
        self.runner = jobs.Runner(self.lib)
        self.client = create_app(self.lib, self.runner).test_client()
        self.addCleanup(engine_pool.close)
        self.base = f"/api/players/{self.player}"
        self.no_engine()

    def no_engine(self) -> None:
        engine_pool.close()
        patch = mock.patch.object(engine_pool, "resolve_engine", side_effect=engine_install.UserFacingError("none"))
        patch.start()
        self.addCleanup(patch.stop)

    def get(self, path: str, status: int = 200):
        response = self.client.get(path)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:300])
        return response.get_json()

    def post(self, path: str, body=None, status: int = 200):
        response = self.client.post(path, json=body or {})
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:300])
        return response.get_json()

    def finding(self, study=True) -> dict:
        return next(f for f in self.lib.findings(self.player) if f["study_worthy"] == study)


class SafetyTests(WebCase):
    def test_host_names(self) -> None:
        for host, status in (
            ("localhost:8000", 200),
            ("127.0.0.1", 200),
            ("[::1]:8000", 200),
            ("evil.example:8000", 403),
            ("127.0.0.1.evil.example", 403),
            ("192.168.1.5:8000", 403),
        ):
            with self.subTest(host=host):
                response = self.client.get("/api/status", headers={"Host": host})
                self.assertEqual(response.status_code, status)
        self.assertTrue(host_allowed("box.lan:80", "box.lan"))
        self.assertTrue(host_allowed("192.168.1.5:8000", "0.0.0.0"))
        self.assertFalse(host_allowed("evil.example", "0.0.0.0"))

    def test_other_websites_cannot_change_anything(self) -> None:
        path = f"{self.base}/today/more"
        for headers, options in (
            ({}, {"data": "size=3", "content_type": "text/plain"}),
            ({}, {"data": {"size": "3"}}),
            ({}, {}),
            ({"Origin": "https://evil.example"}, {"json": {}}),
            ({"Origin": "null"}, {"json": {}}),
            ({"Sec-Fetch-Site": "cross-site"}, {"json": {}}),
        ):
            with self.subTest(headers=headers, options=options):
                self.assertEqual(self.client.post(path, headers=headers, **options).status_code, 403)
        removal = self.client.delete(self.base, headers={"Origin": "https://evil.example"})
        self.assertEqual(removal.status_code, 403)
        embedded = self.client.get("/api/status", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(embedded.status_code, 403)
        own = self.client.post(
            path,
            headers={"Origin": "http://localhost"},
            data={"size": "3"},
            content_type="multipart/form-data",
        )
        self.assertEqual(own.status_code, 200)

    def test_only_web_links_get_out(self) -> None:
        paths = [f"{self.base}/games", f"{self.base}/games/1?answers=1", f"{self.base}/findings/1"]
        for path in paths:
            self.assertNotIn("javascript:", self.client.get(path).get_data(as_text=True))
        card = self.finding()["card_id"]
        sheet = self.post(f"{self.base}/cards/{card}/reveal")
        self.assertEqual(sheet["url"], "")
        self.assertEqual(api.web_safe({"url": "https://lichess.org/x"})["url"], "https://lichess.org/x")

    def test_headers(self) -> None:
        response = self.client.get("/api/status")
        self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        self.assertNotIn("script-src 'unsafe", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_errors_are_plain_json(self) -> None:
        self.assertEqual(self.get("/api/nothing", 404)["code"], "not_found")
        self.assertEqual(self.get(f"{self.base}/today?size=lots", 400)["code"], "bad_request")
        bad = self.client.post(f"{self.base}/today/more", data="{", content_type="application/json")
        self.assertEqual((bad.status_code, bad.get_json()["code"]), (400, "bad_request"))
        with mock.patch.object(training, "today", side_effect=RuntimeError("secret detail")):
            with self.assertLogs(level="ERROR"):
                body = self.get(f"{self.base}/today", 500)
        self.assertEqual(body["code"], "bug")
        self.assertNotIn("secret", json.dumps(body))

    def test_ids_belong_to_the_player_in_the_address(self) -> None:
        other = self.lib.ensure_player("lichess", "someone_else")["id"]
        self.lib.save_game(
            self.player, make_analysis("g2", let_slip_fen=QUEEN_FEN, let_slip_ply=9, result="loss")
        )
        finding = self.finding()
        playout = self.lib.playouts(self.player)[0]["id"]
        for method, path in (
            ("get", f"cards/{finding['card_id']}"),
            ("post", f"cards/{finding['card_id']}/hint"),
            ("post", f"cards/{finding['card_id']}/reveal"),
            ("post", f"cards/{finding['card_id']}/answer"),
            ("get", f"games/{finding['game_id']}"),
            ("get", f"findings/{finding['id']}"),
            ("post", f"findings/{finding['id']}/card"),
            ("post", f"findings/{finding['id']}/ai-note"),
            ("get", f"playouts/{playout}"),
            ("post", f"playouts/{playout}/move"),
            ("post", f"playouts/{playout}/start"),
            ("post", f"playouts/{playout}/give-up"),
        ):
            for pid in (other, 999):
                with self.subTest(path=path, player=pid):
                    options = {"json": {}} if method == "post" else {}
                    response = getattr(self.client, method)(f"/api/players/{pid}/{path}", **options)
                    self.assertEqual(response.status_code, 404)
        self.assertEqual(self.lib.attempts(self.player), [])


class PracticeTests(WebCase):
    def test_nothing_before_the_answer_gives_it_away(self) -> None:
        self.lib.save_repeats(self.player, [make_repeat()])
        card = self.finding()["card_id"]
        for path in (
            "/api/status",
            f"{self.base}/today",
            f"{self.base}/cards/{card}",
            f"{self.base}/weaknesses",
            f"{self.base}/weaknesses/missed_tactic",
            f"{self.base}/games/1",
            f"{self.base}/repeats",
        ):
            with self.subTest(path=path):
                text = self.client.get(path).get_data(as_text=True)
                self.assertNotIn("Qxf7", text)
                self.assertNotRegex(text, r'"(best\w*|note|pv\w*|line\w*|solution\w*)"')
        wrong = self.post(f"{self.base}/cards/{card}/answer", {"move": "h5h4"})
        self.assertFalse(wrong["correct"])
        self.assertNotIn("h5f7", json.dumps({k: v for k, v in wrong.items() if k != "legal"}))

    def test_a_card_from_start_to_finish(self) -> None:
        listed = self.get(f"{self.base}/today?size=1")
        self.assertEqual(listed["summary"], {"total": 1, "done": 0, "remaining": 1})
        self.assertEqual(listed["cards"][0]["state"], "new")
        card = f"{self.base}/cards/{listed['cards'][0]['id']}"
        self.assertIn("h5f7", self.get(card)["legal"])
        self.post(f"{card}/answer", {"move": "h5a1"}, 400)
        self.assertTrue(self.post(f"{card}/hint")["recorded"])
        self.assertEqual(self.get(f"{self.base}/today?size=1")["cards"][0]["state"], "again")
        self.get(f"{card}?again=1")
        done = self.post(f"{card}/answer", {"move": "Qxf7#"})
        self.assertTrue(done["done"] and done["clean"])
        self.assertEqual(self.get(f"{self.base}/today?size=1")["cards"], [])
        self.assertEqual(len(self.post(f"{self.base}/today/more", {"size": 2})["cards"]), 2)

    def test_try_it(self) -> None:
        finding = self.finding()
        with self.lib.write() as con:
            con.execute("DELETE FROM cards")
        made = self.post(f"{self.base}/findings/{finding['id']}/card")["card_id"]
        self.assertEqual(self.get(f"{self.base}/cards/{made}")["fen"], finding["fen"])
        slip = self.finding(study=False)
        self.assertEqual(self.post(f"{self.base}/findings/{slip['id']}/card", status=400)["code"], "too_small")

    def test_a_preview_opens_no_new_showing(self) -> None:
        card = self.finding()["card_id"]
        self.get(f"{self.base}/cards/{card}")
        self.post(f"{self.base}/cards/{card}/hint")
        before = self.lib.card(card)
        shown = self.get(f"{self.base}/cards/{card}?preview=1&again=1")
        self.assertEqual(shown, {"id": card, "fen": before["fen"], "side": "white"})
        self.assertEqual(self.lib.card(card), before)

    def test_practice_of_one_weakness(self) -> None:
        cards = self.get(f"{self.base}/today?category=missed_tactic&size=3")["cards"]
        self.assertEqual({self.lib.card(c["id"])["category"] for c in cards}, {"missed_tactic"})
        self.get(f"{self.base}/today?category=nonsense", 400)


class ReviewTests(WebCase):
    def test_weaknesses(self) -> None:
        body = self.get(f"{self.base}/weaknesses")
        group = body["weaknesses"][0]
        self.assertEqual((body["games"], group["label"], group["count"]), (1, "Missed a winning tactic", 1))
        self.assertEqual(set(group["concept"]), {"what", "why", "fix", "habit"})
        self.assertEqual(group["progress"]["total"], 1)
        self.assertEqual(group["examples"][0]["played"]["san"], "Qh4")
        self.get(f"{self.base}/weaknesses/allowed_fork", 404)

    def test_game_with_moves(self) -> None:
        body = self.get(f"{self.base}/games/1")
        self.assertEqual([m["san"] for m in body["moves"]][-2:], ["Qh4", "Nf6"])
        mistake = body["moves"][6]
        self.assertEqual((mistake["win_before"], mistake["clock"]), (86.0, 570.0))
        self.assertEqual(mistake["finding_id"], self.finding()["id"])
        self.assertIsNone(body["moves"][2]["win_before"])
        self.assertEqual(self.get(f"{self.base}/games")["total"], 1)
        self.assertEqual(self.get(f"{self.base}/games?result=loss")["games"], [])
        self.get(f"{self.base}/games?limit=0", 400)

    def test_finding_with_both_lines(self) -> None:
        full = self.get(f"{self.base}/findings/{self.finding()['id']}")["finding"]
        self.assertEqual([m["san"] for m in full["played_line"]], ["Qh4", "Nf6"])
        self.assertEqual([m["san"] for m in full["best_line"]], ["Qxf7#"])
        self.assertTrue(full["note"] and full["verdict"])
        answers = self.get(f"{self.base}/games/1?answers=1")["findings"]
        self.assertIn(full, answers)

    def test_ai_note_falls_back(self) -> None:
        note = self.post(f"{self.base}/findings/{self.finding()['id']}/ai-note")
        self.assertEqual(note["source"], "template")

    def test_progress_and_repeats(self) -> None:
        self.assertEqual(self.get(f"{self.base}/progress")["stats"]["games"], 1)
        self.assertEqual(len(self.get(f"{self.base}/progress?bucket=5")["trend"]), 1)
        self.lib.save_repeats(self.player, [make_repeat()])
        repeat = self.get(f"{self.base}/repeats")["repeats"][0]
        self.assertEqual(repeat["examples"][0]["date"], "2026-01-01")
        full = self.get(f"{self.base}/repeats/{repeat['id']}")["repeat"]
        self.assertEqual(full["best"]["san"], "e4")
        self.get(f"{self.base}/repeats/99", 404)


class PageTests(WebCase):
    def test_every_page_opens(self) -> None:
        self.lib.save_game(
            self.player, make_analysis("g2", let_slip_fen=QUEEN_FEN, let_slip_ply=9, result="loss")
        )
        p = f"/p/{self.player}"
        pages = ["/setup", "/settings", f"{p}/games/1", f"{p}/playouts/1", f"{p}/practice?category=hung_piece"]
        pages += [f"{p}/{name}" for name in ("today", "practice", "weaknesses", "games", "progress")]
        for path in pages:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.get("/").headers["Location"], f"{p}/today")
        for path in ("/p/99/today", f"{p}/games/99", f"{p}/nothing", f"{p}/playouts/99"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual((response.status_code, response.mimetype), (404, "text/html"))

    def test_without_players_setup_comes_first(self) -> None:
        self.lib.remove_player(self.player)
        self.assertEqual(self.client.get("/").headers["Location"], "/setup")

    def test_every_endpoint_is_documented(self) -> None:
        text = (Path(__file__).parent.parent / "docs" / "api.md").read_text(encoding="utf-8")
        headings = "\n".join(re.findall(r"^### (.*)", text, re.MULTILINE))
        documented = re.findall(r"`(GET|POST|DELETE) (/[^`]*)`", headings)
        real = [
            (method, rule.rule)
            for rule in self.client.application.url_map.iter_rules()
            if rule.endpoint.startswith("api.") and rule.endpoint != "api.unknown"
            for method in rule.methods - {"HEAD", "OPTIONS"}
        ]

        def plain(endpoints) -> list:
            return sorted((method, re.sub(r"<[^>]*>", "<>", path)) for method, path in endpoints)

        self.assertEqual(plain(documented), plain(real))


def make_result(source, settings):
    result = analysis._describe_game(source, settings)
    result.moves_analyzed = 10
    return result


class JobTests(PipelineCase):
    def setUp(self) -> None:
        super().setUp()
        for target, name in ((engine_pool, "resolve_engine"), (engine_install, "resolve_engine")):
            patch = mock.patch.object(target, name, lambda explicit=None: Path("x"))
            patch.start()
            self.addCleanup(patch.stop)
        self.go = threading.Semaphore(0)  # one permit per game

        def slowly(settings, games, on_game=None, should_stop=None, progress_cb=None):
            for source in games:
                self.go.acquire(timeout=10)
                if should_stop():
                    break
                on_game(make_result(source, settings))

        patch = mock.patch.object(analysis, "run_analysis", slowly)
        patch.start()
        self.addCleanup(patch.stop)
        self.runner = jobs.Runner(self.lib)
        self.client = create_app(self.lib, self.runner).test_client()
        self.addCleanup(self.runner.shutdown)
        self.addCleanup(self.go.release, 50)

    def start(self, username="sample_player", **body) -> dict:
        response = self.client.post("/api/players", json={"username": username, **body})
        self.assertIn(response.status_code, (200, 202), response.get_data(as_text=True))
        return response.get_json()

    def job(self, job_id: str) -> dict:
        return self.client.get(f"/api/jobs/{job_id}").get_json()["job"]

    def wait(self, job_id: str, condition) -> dict:
        deadline = time.time() + 10
        while time.time() < deadline:
            job = self.job(job_id)
            if condition(job):
                return job
            time.sleep(0.01)
        self.fail(f"timed out: {job}")

    def finished(self, job_id: str) -> dict:
        return self.wait(job_id, lambda job: job["status"] not in ("queued", "running"))

    def test_from_username_to_library(self) -> None:
        first = self.start()
        self.assertFalse(first["already_running"])
        again = self.start("SAMPLE_PLAYER")  # a double click
        self.assertTrue(again["already_running"])
        self.assertEqual(again["job"]["id"], first["job"]["id"])
        self.go.release(2)
        job = self.wait(first["job"]["id"], lambda job: job["done"] == 2)
        self.assertEqual((job["phase"], job["total"], job["player_id"]), ("analyzing", 5, self.player))
        self.assertIsNone(job["seconds_left"])  # two games say too little
        self.go.release(1)
        job = self.wait(first["job"]["id"], lambda job: job["done"] == 3)
        self.assertIsNotNone(job["seconds_left"])
        active = self.client.get("/api/status").get_json()["jobs"]  # as after a reload
        self.assertEqual([j["id"] for j in active], [job["id"]])
        self.go.release(2)
        job = self.finished(job["id"])
        self.assertEqual((job["status"], job["result"]["new_games"]), ("done", 5))
        self.assertEqual(self.client.get("/api/jobs").get_json()["jobs"], [])
        update = self.client.post(f"/api/players/{self.player}/update", json={}).get_json()
        self.assertEqual(self.finished(update["job"]["id"])["result"]["already_known"], 5)

    def test_cancel_keeps_what_is_done(self) -> None:
        job = self.start()["job"]
        self.go.release(1)
        self.wait(job["id"], lambda j: j["done"] == 1)
        waiting = self.start("other_player")["job"]
        cancelled = self.client.post(f"/api/jobs/{waiting['id']}/cancel", json={}).get_json()["job"]
        self.assertEqual(cancelled["status"], "cancelled")
        self.client.post(f"/api/jobs/{job['id']}/cancel", json={})
        self.assertTrue(self.job(job["id"])["cancelling"])
        self.go.release(1)
        self.assertEqual(self.finished(job["id"])["status"], "cancelled")
        self.assertEqual(self.lib.stats(self.player)["games"], 1)

    def test_removing_a_player_stops_the_job(self) -> None:
        job = self.start()["job"]
        self.go.release(1)
        self.wait(job["id"], lambda j: j["done"] == 1)
        removed = self.client.delete(f"/api/players/{self.player}", json={})
        self.assertEqual(removed.get_json(), {"removed": True})
        self.go.release(5)
        self.assertEqual(self.finished(job["id"])["status"], "cancelled")
        self.assertEqual(self.lib.players(), [])

    def test_removal_during_a_save_is_not_an_error(self) -> None:
        job = jobs.Job("analysis", ("x",), lambda j: self.lib.save_game(self.player, make_analysis()))
        job.player_removed = True
        self.lib.remove_player(self.player)
        self.runner._add("engine", job)
        self.assertEqual(self.finished(job.id)["status"], "cancelled")

    def test_upload(self) -> None:
        def upload(name="games.pgn", content=SAMPLE.read_bytes(), **fields):
            data = {"username": "sample_player", "site": "pgn", "pgn": (io.BytesIO(content), name)}
            return self.client.post(
                "/api/players", data={**data, **fields}, headers={"Origin": "http://localhost"}
            )

        self.go.release(10)
        job = upload(max_games="2").get_json()["job"]
        self.assertEqual(self.finished(job["id"])["result"]["new_games"], 2)
        player = self.lib.find_player("pgn", "sample_player")["id"]
        body = self.client.post(f"/api/players/{player}/update", json={})
        self.assertEqual((body.status_code, body.get_json()["code"]), (400, "pgn_missing"))
        failed = self.finished(upload(username="nobody").get_json()["job"]["id"])
        self.assertIn("It has games by", failed["error"])
        self.assertEqual(upload(content=b" ").status_code, 400)
        self.assertEqual(self.client.post("/api/players", json={"username": "x", "site": "pgn"}).status_code, 400)
        big = upload(content=b"x" * (21 * 1024 * 1024))
        self.assertEqual((big.status_code, big.get_json()["code"]), (413, "too_big"))

    def test_wrong_input_starts_nothing(self) -> None:
        for body in (
            {}, {"username": "../bad"}, {"username": "ok_name", "site": "elsewhere"},
            {"username": "ok_name", "max_games": 0}, {"username": "ok_name", "max_games": "many"},
            {"username": "ok_name", "time_class": "x"}, {"username": "ok_name", "thoroughness": 9},
            {"username": ["a"]},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/api/players", json=body).status_code, 400)
        self.assertEqual(self.runner.list(active_only=False), [])

    def test_failures_are_told_plainly(self) -> None:
        with mock.patch.object(sources, "fetch_games", side_effect=RuntimeError("boom")):
            with self.assertLogs(level="ERROR"):
                job = self.finished(self.start()["job"]["id"])
        self.assertEqual(job["status"], "failed")
        self.assertNotIn("boom", job["error"])
        gone = self.client.get("/api/jobs/123")
        self.assertEqual((gone.status_code, gone.get_json()["code"]), (404, "job_gone"))

    def test_engine_setup(self) -> None:
        missing = engine_install.UserFacingError("none")
        with mock.patch.object(engine_pool, "resolve_engine", side_effect=missing):
            refused = self.client.post("/api/players", json={"username": "sample_player"})
            self.assertEqual((refused.status_code, refused.get_json()["code"]), (409, "engine_missing"))
            wait = threading.Event()

            def install(force, progress_cb):
                self.assertFalse(force)
                progress_cb(5, 10)
                wait.wait(10)

            with mock.patch.object(engine_install, "install", install):
                job = self.client.post("/api/engine/install", json={}).get_json()["job"]
                self.wait(job["id"], lambda j: (j["done"], j["total"]) == (5, 10))
                self.assertTrue(self.client.get("/api/status").get_json()["engine"]["installing"])
                queued = self.start()  # may wait in line for the engine
                self.assertEqual(queued["job"]["status"], "queued")
                self.go.release(5)
                wait.set()
                self.assertEqual(self.finished(queued["job"]["id"])["status"], "done")
        self.assertEqual(self.client.post("/api/engine/install", json={}).status_code, 409)
        with mock.patch.object(engine_install, "install") as install:
            again = self.client.post("/api/engine/install", json={"again": True}).get_json()["job"]
            self.assertEqual(self.finished(again["id"])["status"], "done")
        self.assertTrue(install.call_args.kwargs["force"])

    def test_a_wrong_name_is_reported_before_the_engine_download(self) -> None:
        missing = engine_install.UserFacingError("none")
        no_player = engine_install.UserFacingError("There is no such player.")
        body = {"username": "typo", "install_engine": True}
        with mock.patch.object(engine_pool, "resolve_engine", side_effect=missing), mock.patch.object(
            engine_install, "install"
        ) as install, mock.patch.object(sources, "check_player", side_effect=no_player) as check:
            refused = self.client.post("/api/players", json=body)
            self.assertEqual((refused.status_code, refused.get_json()["error"]), (400, str(no_player)))
            self.assertEqual(self.runner.list(active_only=False), [])
            check.side_effect = None
            self.go.release(5)
            started = self.client.post("/api/players", json=body).get_json()
            self.assertEqual(started["engine_job"]["kind"], "engine")
            self.assertEqual(self.finished(started["job"]["id"])["status"], "done")
        install.assert_called_once()

    def test_seconds_left_waits_and_never_grows(self) -> None:
        job = jobs.Job("analysis", ("x",), lambda j: None)
        job.status = "running"
        with mock.patch.object(jobs.time, "time") as now:
            shown = []
            for done, at in ((0, 0), (1, 1), (2, 2), (3, 30), (4, 35), (5, 200), (6, 201)):
                now.return_value = at
                job.progress("analyzing", done, 25, "")
                now.return_value = at + 20  # a long game must not push it up either
                shown.append(job.seconds_left())
        self.assertEqual(shown[:3], [None, None, None])
        self.assertEqual(shown[3], 220)
        self.assertEqual(shown[3:], sorted(shown[3:], reverse=True))

    def test_a_broken_engine_is_a_failure_not_nothing_new(self) -> None:
        def crash(settings, games, on_game=None, should_stop=None, progress_cb=None):
            for source in games:
                if should_stop():
                    break
                result = make_result(source, settings)
                result.error = "EngineTerminatedError: gone"
                on_game(result)

        self.lib.remove_player(self.player)
        with mock.patch.object(analysis, "run_analysis", crash):
            job = self.finished(self.start()["job"]["id"])
        self.assertEqual((job["status"], job["player_id"]), ("failed", None))
        self.assertIn("engine", job["error"])
        self.assertEqual(self.lib.players(), [])

    def test_last_checked_counts_checks_that_find_nothing(self) -> None:
        self.go.release(10)
        self.finished(self.start()["job"]["id"])
        with self.lib.write() as con:
            con.execute("UPDATE games SET analyzed_at = 1000")
            con.execute("UPDATE players SET checked_at = 1000")
        self.finished(self.start()["job"]["id"])
        player = self.client.get(f"/api/players/{self.player}").get_json()["player"]
        self.assertGreater(player["last_checked_at"], time.time() - 60)

    def test_puzzle_download(self) -> None:
        with mock.patch.object(puzzledb, "download_and_build", return_value=7):
            job = self.client.post("/api/puzzles/download", json={}).get_json()["job"]
            self.assertEqual(self.finished(job["id"])["result"], {"puzzles": 7})

    def test_old_runs(self) -> None:
        run = {"id": "sample_player_x", "username": "sample_player", "date": "2026-01-05",
               "games": 4, "new_games": 4, "path": SAMPLE}
        with mock.patch.object(pipeline, "old_runs", lambda lib: [run]):
            listed = self.client.get("/api/old-runs").get_json()["runs"]
            self.assertEqual([r["id"] for r in listed], ["sample_player_x"])
            self.assertNotIn("path", listed[0])
            wrong = self.client.post("/api/old-runs/import", json={"ids": ["../../etc"]})
            self.assertEqual(wrong.status_code, 404)
            self.go.release(4)
            body = self.client.post("/api/old-runs/import", json={"ids": ["sample_player_x"]}).get_json()
        self.assertEqual(self.finished(body["jobs"][0]["id"])["result"]["new_games"], 4)


class SharedEngineTests(unittest.TestCase):
    def test_crash_restarts_once_then_does_without(self) -> None:
        started = []

        def popen(_path):
            started.append(mock.Mock(options={}))
            return started[-1]

        def crash(engine):
            if engine is None:
                return "stored answer"
            raise chess.engine.EngineTerminatedError("gone")

        with mock.patch.object(engine_pool, "resolve_engine", lambda: "x"), mock.patch.object(
            chess.engine.SimpleEngine, "popen_uci", popen
        ):
            shared = engine_pool.SharedEngine()
            self.assertEqual(shared.run(crash), "stored answer")
            self.assertEqual(len(started), 2)
            self.assertIsNotNone(shared.run(lambda engine: engine))
            self.assertEqual(len(started), 3)
            shared.close()

    def test_a_hung_engine_is_given_up(self) -> None:
        script = (
            "import sys\n"
            "for line in sys.stdin:\n"
            "    word = line.split()[0]\n"
            "    reply = {'uci': 'id name Stuck\\nuciok', 'isready': 'readyok'}.get(word)\n"
            "    if reply: print(reply, flush=True)\n"
        )
        make = chess.engine.SimpleEngine.popen_uci

        def popen(_path):
            return make([sys.executable, "-c", script], timeout=2)

        def judge(engine):
            if engine is None:
                return "stored answer"
            return engine.analyse(chess.Board(), limit)

        with mock.patch.object(engine_pool, "resolve_engine", lambda: "x"), mock.patch.object(
            chess.engine.SimpleEngine, "popen_uci", popen
        ), mock.patch.object(engine_pool, "MAX_SECONDS", 0.1):
            limit = engine_pool.in_time(training.DEFAULT_LIMIT)
            shared = engine_pool.SharedEngine()
            self.addCleanup(shared.close)
            result = []
            worker = threading.Thread(target=lambda: result.append(shared.run(judge)), daemon=True)
            worker.start()
            worker.join(15)
        self.assertEqual(result, ["stored answer"])
        for used in (api.GRADE_LIMIT, api.PLAYOUT_LIMIT):
            self.assertIsNotNone(used.time)


@unittest.skipUnless(HAVE_ENGINE, "Stockfish not available")
class EngineTests(WebCase):
    def no_engine(self) -> None:
        pass

    def test_grading(self) -> None:
        card = f"{self.base}/cards/{self.finding()['card_id']}"
        self.get(card)
        wrong = self.post(f"{card}/answer", {"move": "c4f7"})
        self.assertFalse(wrong["correct"])
        self.assertTrue(self.post(f"{card}/answer", {"move": "h5f7"})["done"])

    def test_playout(self) -> None:
        self.lib.save_game(
            self.player, make_analysis("g2", let_slip_fen=PLAYOUT_FEN, let_slip_ply=9, result="loss")
        )
        playout = self.get(f"{self.base}/playouts")["playouts"][0]
        self.assertEqual((playout["side"], playout["status"]), ("white", "new"))
        path = f"{self.base}/playouts/{playout['id']}"
        self.assertEqual(self.post(f"{path}/start")["playout"]["tries"], 1)
        moved = self.post(f"{path}/move", {"move": "Qe2", "history": []})
        self.assertEqual(moved["history"][0], "d1e2")
        again = self.get(path)["playout"]  # after a reload
        self.assertEqual(again["history"], moved["history"])
        self.assertEqual(again["take_back"], moved["take_back"])
        self.assertEqual((again["take_back"]["fen"], again["take_back"]["history"]), (PLAYOUT_FEN, []))
        other = self.post(f"{path}/move", {"move": "Qd2", "history": again["take_back"]["history"]})
        self.assertIsNone(other["take_back"])
        self.assertEqual(self.post(f"{path}/give-up")["playout"]["status"], "given_up")
        self.post(f"{path}/move", {"move": "e1e2", "history": "d1e2"}, 400)


if __name__ == "__main__":
    unittest.main()
