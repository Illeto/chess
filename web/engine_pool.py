"""Engine processes for the web app, one per purpose and shared by all requests.

Grading and playing on from a winning position never share a process: the opponent there is
set to play weakly, which must not leak into judging moves. Analyses open their own engine.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Callable, Dict, Optional, TypeVar

import chess.engine

from blab.engine_install import resolve_engine
from blab.errors import UserFacingError

T = TypeVar("T")


class SharedEngine:
    """Started on first use, one request at a time, started again after a crash."""

    def __init__(self, options: Optional[Dict[str, int]] = None) -> None:
        self._options = options or {}
        self._engine: Optional[chess.engine.SimpleEngine] = None
        self._lock = threading.Lock()

    def run(self, work: Callable[[Optional[chess.engine.SimpleEngine]], T]) -> T:
        """Call ``work(engine)``, with None if there is no engine or it cannot be started."""
        with self._lock:
            try:
                return work(self._start())
            except chess.engine.EngineError:
                self._stop()
            try:
                return work(self._start())
            except chess.engine.EngineError:
                self._stop()
                return work(None)

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _start(self) -> Optional[chess.engine.SimpleEngine]:
        if self._engine is None:
            try:
                self._engine = chess.engine.SimpleEngine.popen_uci(str(resolve_engine()))
            except (UserFacingError, OSError, chess.engine.EngineError, asyncio.TimeoutError):
                return None
            self._engine.configure({k: v for k, v in self._options.items() if k in self._engine.options})
        return self._engine

    def _stop(self) -> None:
        engine, self._engine = self._engine, None
        if engine is not None:
            try:
                engine.quit()
            except (chess.engine.EngineError, asyncio.TimeoutError):
                engine.close()


grader = SharedEngine()
# The weakest setting is still a decent club player when it matters; the audience is not.
opponent = SharedEngine({"Skill Level": 0})


def ready() -> bool:
    try:
        resolve_engine()
        return True
    except UserFacingError:
        return False


def close() -> None:
    grader.close()
    opponent.close()
