"""Tests use empty data folders of their own, so an engine installed in the real one is named
here, before any test hides it."""

import os

from blab.engine_install import resolve_engine
from blab.errors import UserFacingError

try:
    os.environ["STOCKFISH_EXECUTABLE"] = str(resolve_engine())
except UserFacingError:
    pass  # tests that need an engine are skipped
