"""Where Blunder Lab keeps its files.

Everything lives in one folder, ``~/.blunder_lab`` (override with ``BLAB_HOME``), so
the app finds the same data whichever folder it is started from. Older checkouts kept
``analysis/``, ``engines/`` and ``data/`` next to the code; those are still read.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

CODE_DIR = Path(__file__).resolve().parent.parent


def home() -> Path:
    override = os.environ.get("BLAB_HOME")
    return Path(override).expanduser() if override else Path.home() / ".blunder_lab"


def analysis_dir() -> Path:
    return home() / "analysis"


def engine_dir() -> Path:
    return home() / "engines" / "stockfish"


def data_dir() -> Path:
    return home() / "data"


def legacy_dirs(relative: str) -> List[Path]:
    """Pre-``BLAB_HOME`` locations of ``relative``: the current folder, then the checkout."""
    found: List[Path] = []
    for base in (Path.cwd(), CODE_DIR):
        candidate = (base / relative).resolve()
        if candidate not in found:
            found.append(candidate)
    return found
