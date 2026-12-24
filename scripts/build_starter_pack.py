#!/usr/bin/env python3
"""Rebuild blab/pack/starter.tsv.gz from the Lichess puzzle file (CC0).

    python scripts/build_starter_pack.py path/to/lichess_db_puzzle.csv.zst

Download the file first from https://database.lichess.org/#puzzles (about 300 MB). The
whole file is read, so the choice is spread over all of it, and the result is the same
every time for the same input. Needs the ``zstandard`` package. Maintainers only: the
app never runs this.
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from blab import pack, puzzledb  # noqa: E402

MAX_RATING = 1499  # the end of a full rating band
MIN_POPULARITY = 90
MIN_PLAYS = 1000
CAP = 64  # puzzles per theme and 100-point rating band
MAX_BYTES = 400_000


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="lichess_db_puzzle.csv.zst")
    parser.add_argument("--output", type=Path, default=pack.PACK_FILE)
    parser.add_argument("--cap", type=int, default=CAP)
    args = parser.parse_args()

    import zstandard

    with args.source.open("rb") as raw:
        reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
        with io.TextIOWrapper(reader, encoding="utf-8", newline="") as text:
            lines = csv.reader(text)
            next(lines)  # header
            chosen = puzzledb.select_rows(
                lines, MAX_RATING, min_popularity=MIN_POPULARITY, min_plays=MIN_PLAYS, cap=args.cap
            )
    puzzles = [puzzle for puzzle in map(puzzledb.to_puzzle, chosen) if puzzle]
    print(f"{len(chosen)} chosen, {len(chosen) - len(puzzles)} dropped as not legal")
    puzzles.sort(key=lambda puzzle: (puzzle.themes, puzzle.rating, puzzle.puzzle_id))
    size = pack.write(args.output, puzzles)
    print(f"{len(puzzles)} puzzles, {size} bytes -> {args.output}")
    print("per band: ", dict(sorted(Counter(p.rating // 100 * 100 for p in puzzles).items())))
    print("per theme:", dict(Counter(t for p in puzzles for t in p.themes.split()).most_common()))
    if size > MAX_BYTES:
        print(f"Too big: the limit is {MAX_BYTES} bytes. Lower --cap.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
