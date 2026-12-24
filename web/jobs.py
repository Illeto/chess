"""Work that takes longer than a page load: analysing games, and the two downloads.

Jobs live in memory. Their results do not: every game is in the library as soon as it is
finished, so a stopped or lost job is picked up again by simply starting a new one.
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
import time
import uuid
from typing import Callable, Dict, List, Optional

from blab import engine_install, pipeline, puzzledb, sources
from blab.errors import UserFacingError
from blab.library import Library
from blab.models import AnalysisSettings

from . import engine_pool

log = logging.getLogger(__name__)

# thoroughness -> (depth for every move, depth for suspected mistakes)
THOROUGHNESS = {"quick": (8, 14), "normal": (10, 16), "deep": (13, 20)}
ACTIVE = ("queued", "running")
KEEP = 30  # finished jobs to remember
ESTIMATE_AFTER = 3  # games; one alone can be five times as long as the next


class Cancelled(Exception):
    pass


class Job:
    """One piece of background work. Its thread writes the fields, any request reads them."""

    def __init__(self, kind: str, key: tuple, work: Callable[["Job"], None], **about) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.key = key
        self.work = work
        self.status = "queued"
        self.phase = "queued"
        self.done = 0
        self.total = 0
        self.label = ""
        self.error: Optional[str] = None
        self.result: Optional[dict] = None
        self.about = about
        self.player_removed = False
        self.created_at = time.time()
        self.finished_at: Optional[float] = None
        self._phase_started = time.time()
        self._seconds_left: Optional[int] = None
        self._cancel = threading.Event()

    def progress(self, phase: str, done: int, total: int, label: str) -> None:
        if phase != self.phase:
            self._phase_started = time.time()
            self._seconds_left = None
        elif done > self.done and done >= ESTIMATE_AFTER:
            # Only when something is finished: counting the time a long game is taking as if
            # it were done would make the estimate climb while the player watches.
            left = round((time.time() - self._phase_started) / done * (total - done))
            self._seconds_left = min(left, self._seconds_left or left)
        self.phase, self.done, self.total, self.label = phase, done, total, label

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def seconds_left(self) -> Optional[int]:
        """An estimate once a few games are finished. It never goes up."""
        return self._seconds_left if self.status == "running" else None

    def public(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "phase": self.phase,
            "done": self.done,
            "total": self.total,
            "label": self.label,
            "seconds_left": self.seconds_left(),
            "cancelling": self.cancelled() and self.status in ACTIVE,
            "error": self.error,
            "result": self.result,
            "created_at": round(self.created_at, 1),
            "finished_at": self.finished_at and round(self.finished_at, 1),
            **self.about,
        }


class Runner:
    """Runs jobs in order, one at a time per lane.

    Installing the engine shares a lane with the analyses, so an analysis asked for during
    the install simply waits for it. The puzzle download needs no engine and has its own.
    """

    def __init__(self, lib: Library) -> None:
        self.lib = lib
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()
        self._lanes: Dict[str, "queue.Queue[Job]"] = {}
        self._threads: List[threading.Thread] = []

    # ---------- asking for work ----------

    def analyse(
        self,
        site: str,
        username: str,
        thoroughness: str = "normal",
        pgn: Optional[str] = None,
        max_games: int = pipeline.DEFAULT_GAMES,
        time_class: Optional[str] = None,
        player_id: Optional[int] = None,
    ) -> Job:
        """Get a player's new games, from the site or from PGN text, and analyse them."""
        digest = hashlib.sha256(pgn.encode("utf-8")).hexdigest() if pgn is not None else ""

        def work(job: Job) -> None:
            games = None
            if pgn is not None:
                job.progress("fetching", 0, 0, "Reading the PGN file")
                games = sources.load_pgn(pgn, username)
            self._update(job, site, username, thoroughness, games, max_games, time_class)

        return self._add(
            "engine",
            Job(
                "analysis",
                ("analysis", site, username.casefold(), digest),
                work,
                player_id=player_id,
                site=site,
                username=username,
            ),
        )

    def import_old_runs(self, username: str, runs: List[dict], thoroughness: str = "normal") -> Job:
        """Analyse the games of folders made by version 1, for one player."""
        player = self.lib.find_player("chesscom", username)

        def work(job: Job) -> None:
            job.progress("fetching", 0, 0, "Reading your older games")
            games = pipeline.old_run_games(username, [run["path"] for run in runs])
            self._update(job, "chesscom", username, thoroughness, games, None, None)

        return self._add(
            "engine",
            Job(
                "import",
                ("import", username.casefold(), *sorted(run["id"] for run in runs)),
                work,
                player_id=player["id"] if player else None,
                site="chesscom",
                username=username,
            ),
        )

    def install_engine(self, again: bool = False) -> Job:
        def work(job: Job) -> None:
            job.progress("downloading", 0, 0, "Getting the chess engine")
            engine_pool.close()  # Windows cannot replace a program that is running
            engine_install.install(force=again, progress_cb=self._download(job, "Getting the chess engine"))

        return self._add("engine", Job("engine", ("engine",), work))

    def download_puzzles(self) -> Job:
        def work(job: Job) -> None:
            job.progress("downloading", 0, 0, "Getting more puzzles")
            count = puzzledb.download_and_build(progress_cb=self._download(job, "Getting more puzzles"))
            job.result = {"puzzles": count}

        return self._add("puzzles", Job("puzzles", ("puzzles",), work))

    # ---------- looking and stopping ----------

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, active_only: bool = True, kind: Optional[str] = None) -> List[Job]:
        """Newest first."""
        with self._lock:
            jobs = list(self._jobs.values())
        return [
            job
            for job in reversed(jobs)
            if (not active_only or job.status in ACTIVE) and kind in (None, job.kind)
        ]

    def cancel(self, job: Job) -> None:
        """Stops a running job after the game it is on. Finished games stay."""
        job.cancel()
        with self._lock:
            if job.status == "queued":
                self._finish(job, "cancelled")

    def forget_player(self, player: dict) -> None:
        """The player is being deleted: nothing may be saved for them any more."""
        for job in self.list():
            same_name = (job.about.get("site"), str(job.about.get("username")).casefold()) == (
                player["site"],
                player["username"].casefold(),
            )
            if same_name:
                job.player_removed = True
                self.cancel(job)

    def shutdown(self, timeout: float = 3.0) -> bool:
        """Stop everything; False if something is still busy after ``timeout`` seconds."""
        for job in self.list():
            self.cancel(job)
        deadline = time.time() + timeout
        while self.list() and time.time() < deadline:
            time.sleep(0.05)
        return not self.list()

    # ---------- doing the work ----------

    def _add(self, lane: str, job: Job) -> Job:
        """Queue the job, unless the same one is already waiting or running."""
        with self._lock:
            for other in self._jobs.values():
                if other.key == job.key and other.status in ACTIVE and not other.cancelled():
                    return other
            finished = [j for j in self._jobs.values() if j.status not in ACTIVE]
            for old in finished[: max(0, len(finished) - KEEP)]:
                del self._jobs[old.id]
            self._jobs[job.id] = job
            if lane not in self._lanes:
                self._lanes[lane] = queue.Queue()
                threading.Thread(target=self._work, args=(self._lanes[lane],), daemon=True).start()
            self._lanes[lane].put(job)
        return job

    def _work(self, lane: "queue.Queue[Job]") -> None:
        while True:
            job = lane.get()
            with self._lock:
                if job.status != "queued":  # cancelled while it waited
                    continue
                job.status = "running"
            status = "done"
            try:
                job.work(job)
                if job.cancelled():
                    status = "cancelled"
            except Cancelled:
                status = "cancelled"
            except UserFacingError as exc:
                status = "failed"
                job.error = str(exc)
            except Exception:
                if job.player_removed:  # the game had nobody left to belong to
                    status = "cancelled"
                else:
                    log.exception("Background job failed")
                    status = "failed"
                    job.error = (
                        "Something went wrong. Try again; games that were finished are saved. "
                        "The details are in the window Blunder Lab was started from."
                    )
            with self._lock:
                self._finish(job, status)

    @staticmethod
    def _finish(job: Job, status: str) -> None:
        job.work = lambda _job: None  # an uploaded PGN can be 20 MB
        job.finished_at = time.time()
        job.phase = job.status = status
        job.label = ""

    @staticmethod
    def _download(job: Job, label: str) -> Callable[[int, int], None]:
        def show(done: int, total: int) -> None:
            if job.cancelled():
                raise Cancelled
            job.progress("downloading", done, total, label)

        return show

    def _update(self, job, site, username, thoroughness, games, max_games, time_class) -> None:
        depth, verify_depth = THOROUGHNESS[thoroughness]
        settings = AnalysisSettings(
            username=username,
            engine_path=engine_install.resolve_engine(),
            depth=depth,
            verify_depth=verify_depth,
        )

        def on_player(player: dict) -> None:
            job.about["player_id"] = player["id"]
            if job.player_removed:  # deleted while the games were being fetched
                self.lib.remove_player(player["id"])
                raise Cancelled

        try:
            update = pipeline.update_player(
                self.lib,
                site,
                username,
                settings,
                games=games,
                max_games=max_games,
                time_class=time_class,
                progress=job.progress,
                on_player=on_player,
                should_stop=job.cancelled,
            )
        finally:
            # Stopped, or the engine broke, before there was anything to keep.
            player_id = job.about.get("player_id")
            if player_id and not self.lib.get_player(player_id):
                job.about["player_id"] = None
        job.result = {
            "new_games": update.new_games,
            "already_known": update.already_known,
            "failed_games": update.failed,
            "variants_left_out": update.skipped_variants,
            "big_moments": sum(f.study_worthy for a in update.analyses for f in a.findings),
            "repeats": update.repeats,
        }
